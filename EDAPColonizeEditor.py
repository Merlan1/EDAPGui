from __future__ import annotations

import tkinter as tk
from tkinter import ttk, messagebox
import json
import os
import threading
import time
from typing import TypedDict

from ConstructionAssist import MarketSearchError, get_needs, rank_markets
from EDlogger import logger
from FleetCarrierMonitorDataParser import FleetCarrierMonitorDataParser, FleetCarrierCargo


class ResourcesRequired(TypedDict):
    """ The resources (commodities) required as stored in the Construction data json file. """
    name: str
    name_localised: str
    required_amount: int
    provided_amount: int
    payment: int


class CommodityDict(TypedDict):
    """ Commodity. """
    name: str
    name_localised: str
    required_amount: int
    provided_amount: int
    payment: int
    need: int
    on_fleet_carrier: int
    to_buy: int


class TkCommodity:
    def __init__(self, name="", name_localised="", required=0, provided=0, need=0, payment=0, on_fleetcarrier=0,
                 to_buy=0):
        self.name = tk.StringVar(value=name)
        self.name_localised = tk.StringVar(value=name_localised)
        self.need = tk.IntVar(value=need)
        self.required = tk.IntVar(value=required)
        self.provided = tk.IntVar(value=provided)
        self.payment = tk.IntVar(value=payment)
        self.on_fleetcarrier = tk.IntVar(value=on_fleetcarrier)
        self.to_buy = tk.IntVar(value=to_buy)


class TkConstructionSite:
    def __init__(self, system_name="", station_name="", market_id=0, include=True, construction_progress=0.0,
                 construction_complete=False, construction_failed=False):
        self.system_name = tk.StringVar(value=system_name)
        self.station_name = tk.StringVar(value=station_name)
        self.station_display_name = tk.StringVar(value=station_name)
        self.market_id = tk.IntVar(value=market_id)
        self.include = tk.BooleanVar(value=include)
        self.construction_progress = tk.DoubleVar(value=construction_progress)
        self.construction_complete = tk.BooleanVar(value=construction_complete)
        self.construction_failed = tk.BooleanVar(value=construction_failed)
        self.commodities = []  # list[Commodity]
        self.total = tk.StringVar()


class ConstructionSites:
    def __init__(self):
        self.sites = []


def get_resources_required_list(const_sites, const_id: int) -> list[ResourcesRequired] | None:
    """ Gets the sorted resources required for a construction site.
    @param const_sites:
    @param const_id: The construction ID i.e. 4262713859
    @return A list of FleetCarrierRawCargo items
    """
    # TODO - move this to a Fleet Carrier CAPI data class
    if const_id not in const_sites:
        return None

    site = const_sites[const_id]
    raw_res_required_list = site['ResourcesRequired']
    res_required = [ResourcesRequired(name=item["Name"],
                                      name_localised=item["Name_Localised"],
                                      required_amount=item["RequiredAmount"],
                                      provided_amount=item["ProvidedAmount"],
                                      payment=item["Payment"]
                                      ) for item in raw_res_required_list]

    # Sort alphabetically
    res_required = sorted(res_required, key=lambda x: x['name_localised'].lower())

    return res_required


def get_resources_required_dict(const_sites, const_id: int) -> dict[str, ResourcesRequired] | None:
    """ Gets the resources required for a construction site.
    @param const_sites:
    @param const_id: The construction ID i.e. 4262713859
    @return A list of FleetCarrierRawCargo items
    """
    # TODO - move this to a Fleet Carrier CAPI data class
    if const_id not in const_sites:
        return None

    # Get the raw list.
    res_required_list = get_resources_required_list(const_sites, const_id)
    if not res_required_list:
        return None

    res_required: dict[str, ResourcesRequired] = {}

    for item in res_required_list:
        loc_name = item['name_localised']
        res_required[loc_name] = item

    return res_required


class ColonizeEditorTab:
    def __init__(self, ed_ap, cb, assist_var=None, assist_command=None):
        self.ap = ed_ap
        self.ap_ckb = cb
        self.assist_var = assist_var  # Construction Assist checkbox state
        self.assist_command = assist_command  # Called when the checkbox is clicked
        self.assist_settings = {}
        self._market_search = None
        self.tk_const_sites = ConstructionSites()
        self.const_sites = None
        self.frame = None
        self.file_watcher_thread = None
        self.last_modified_time = None
        self.tk_commodities = []
        self.commodities: dict[str, CommodityDict] = {}
        self._filepath = './configs/construction.json'
        self._fleetcarrier_cargo = dict[str, FleetCarrierCargo]

    def create_waypoints_tab(self, parent):
        self.frame = ttk.Frame(parent)

        # Main container for the waypoints tab
        waypoints_container = ttk.Frame(self.frame)
        waypoints_container.pack(fill="both", expand=True, padx=5, pady=5)

        # File operations buttons
        file_ops_frame = ttk.Frame(waypoints_container)
        file_ops_frame.pack(fill="x", pady=5)
        ttk.Button(file_ops_frame, text="Open", command=self.load_const_file).pack(side="left", padx=2)

        self.save_button = ttk.Button(file_ops_frame, text="Save", command=self.save_const_file)
        self.save_button.pack(side="left", padx=2)
        self.save_button.config(state="disabled")

        # notebook pages
        # nb = ttk.Notebook(waypoints_container)
        # nb.pack(fill="both", expand=True, padx=5, pady=5)
        #
        # page0 = ttk.Frame(nb)
        # nb.add(page0, text="Waypoints")  # main page

        # === WAYPOINT TAB ===
        # Top frame for waypoints list and buttons
        top_frame = ttk.Frame(waypoints_container)
        top_frame.pack(fill="x", expand=False, pady=5)

        station_frame = ttk.LabelFrame(top_frame, text="Constructions")
        station_frame.pack(side="left", fill="both", expand=True, padx=(0, 5))

        # Waypoints list (Treeview)
        columns = ("include", "system_name", "station_name", "progress")
        self.waypoints_tree = ttk.Treeview(station_frame, columns=columns, show="headings", height=3)

        self.waypoints_tree.heading("include", text="Include")
        self.waypoints_tree.heading("system_name", text="System Name")
        self.waypoints_tree.heading("station_name", text="Station Name")
        self.waypoints_tree.heading("progress", text="Progress")

        self.waypoints_tree.column("include", width=15, anchor=tk.CENTER)
        self.waypoints_tree.column("system_name", width=200)
        self.waypoints_tree.column("station_name", width=200)
        self.waypoints_tree.column("progress", width=20, anchor=tk.CENTER)

        self.waypoints_tree.pack(side="left", fill="both", expand=True)

        # self.waypoints_tree.bind("<<TreeviewSelect>>", self.on_waypoint_select)
        self.waypoints_tree.bind("<Button-1>", self.on_tree_click)

        # Waypoint buttons
        waypoint_buttons_frame = ttk.Frame(station_frame)
        waypoint_buttons_frame.pack(side="right", fill="y", padx=(5, 5))
        ttk.Button(waypoint_buttons_frame, text="Del", command=self.delete_waypoint).pack(padx=5, pady=2, fill="x")

        # Bottom frame for waypoint options and commodity lists
        bottom_frame = ttk.Frame(waypoints_container)
        bottom_frame.pack(fill="both", expand=True, pady=5)

        # --- Buy/Sell Commodities ---
        comm_frame = ttk.Frame(bottom_frame)
        comm_frame.pack(side="top", fill="both", expand=True, pady=(5, 0))

        # Commodities
        commodities_frame = ttk.LabelFrame(comm_frame, text="Commodities")
        commodities_frame.pack(side="left", fill="both", expand=True, padx=(0, 5))
        self.commodities_tree = self.create_commodity_list(commodities_frame)

        self.create_construction_assist(waypoints_container)

    def create_construction_assist(self, parent):
        frame = ttk.LabelFrame(parent, text="Construction Assist (orbital sites)", padding=(5, 5))
        frame.pack(fill="x", pady=5)
        frame.columnconfigure([1, 3], weight=1)

        fields = [("Search near system (blank = site)", "Construction_SearchSystem"),
                  ("Max distance (ly)", "Construction_MaxDistance"),
                  ("Max distance from star (ls)", "Construction_MaxArrivalLS"),
                  ("Max age of market data (days)", "Construction_MaxDaysAgo"),
                  ("Site's Galaxy Map bookmark type", "Construction_GalBookmarkType"),
                  ("Bookmark number (0 = use Nav Panel)", "Construction_GalBookmarkNumber")]
        for i, (text, key) in enumerate(fields):
            var = tk.StringVar(value=str(self.ap.config[key]))
            self.assist_settings[key] = var
            row, col = divmod(i, 2)
            ttk.Label(frame, text=text).grid(row=row, column=col * 2, padx=5, pady=2, sticky="w")
            if key == "Construction_GalBookmarkType":
                entry = ttk.Combobox(frame, textvariable=var, state="readonly",
                                     values=["Favorite", "System", "Body", "Station", "Settlement"])
            else:
                entry = ttk.Entry(frame, textvariable=var)
            entry.grid(row=row, column=col * 2 + 1, padx=5, pady=2, sticky="ew")

        buttons = ttk.Frame(frame)
        buttons.grid(row=3, column=0, columnspan=4, sticky="ew", pady=5)
        self.find_button = ttk.Button(buttons, text="Find Markets", command=self.find_markets)
        self.find_button.pack(side="left", padx=5)
        ttk.Checkbutton(buttons, text="Construction Assist", variable=self.assist_var,
                        command=self.assist_command).pack(side="left", padx=5)
        self.dock_by_hand_var = tk.BooleanVar(value=bool(self.ap.config["Construction_DockByHand"]))
        ttk.Checkbutton(buttons, text="I dock at Dodec stations by hand", variable=self.dock_by_hand_var,
                        command=self.apply_assist_options).pack(side="left", padx=5)
        self.planet_ports_var = tk.BooleanVar(value=bool(self.ap.config["Construction_PlanetPorts"]))
        ttk.Checkbutton(buttons, text="Planetary ports (experimental)", variable=self.planet_ports_var,
                        command=self.apply_assist_options).pack(side="left", padx=5)
        self.assist_status = ttk.Label(buttons, text="")
        self.assist_status.pack(side="left", padx=5)

        columns = {"station": ("Market", 150), "system": ("System", 150), "distance": ("ly", 40),
                   "arrival": ("ls", 50), "units": ("Units", 50), "goods": ("To buy there", 250)}
        self.assist_views = ttk.Notebook(frame)
        self.assist_views.grid(row=4, column=0, columnspan=4, sticky="ew", padx=5, pady=2)
        self.progress_frame = ttk.Frame(self.assist_views, padding=(5, 5))
        self.markets_frame = ttk.Frame(self.assist_views, padding=(5, 5))
        self.assist_views.add(self.progress_frame, text="Progress")
        self.assist_views.add(self.markets_frame, text="Markets")
        self.create_assist_progress(self.progress_frame)

        self.markets_tree = ttk.Treeview(self.markets_frame, columns=list(columns), show="headings", height=8)
        for name, (text, width) in columns.items():
            self.markets_tree.heading(name, text=text)
            self.markets_tree.column(name, width=width, anchor=tk.W)
        self.markets_tree.pack(fill="both", expand=True)

    def create_assist_progress(self, parent):
        parent.columnconfigure(1, weight=1)
        self.progress_vars = {}
        for row, name in enumerate(["Now", "Trip", "Hold", "Site", "Still needed", "Time left", "This run"]):
            var = tk.StringVar(value="-")
            self.progress_vars[name] = var
            ttk.Label(parent, text=name + ":").grid(row=row, column=0, sticky="nw", padx=(0, 10))
            # The small width keeps long texts from making the window wider
            label = ttk.Label(parent, textvariable=var, justify="left", width=1, wraplength=600)
            label.grid(row=row, column=1, sticky="ew")
            # Long texts continue on the next line
            label.bind("<Configure>", lambda e: e.widget.configure(wraplength=max(e.width - 5, 100)))

        activity_frame = ttk.Frame(parent)
        activity_frame.grid(row=7, column=0, columnspan=2, sticky="ew", pady=(5, 0))
        self.activity_list = tk.Listbox(activity_frame, height=5)
        scrollbar = ttk.Scrollbar(activity_frame, orient="vertical", command=self.activity_list.yview)
        self.activity_list.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.activity_list.pack(side="left", fill="both", expand=True)
        self._last_activity = 0
        parent.after(500, self.update_assist_progress)

    def update_assist_progress(self):
        """ Show what Construction Assist is doing. It runs in another thread, so look at its progress regularly. """
        try:
            self.show_assist_progress()
        except Exception as e:
            logger.warning(f"Could not show the Construction Assist progress: {e}")
        self.progress_frame.after(500, self.update_assist_progress)

    def show_assist_progress(self):
        p = self.ap.construction.progress
        if p.started:
            def minutes(secs):
                return f"{int(secs) // 60}:{int(secs) % 60:02}"

            now = time.time()
            left = sum(p.needs.values())
            needs = sorted(p.needs.items(), key=lambda x: -x[1])
            secs_left = p.secs_left()
            if not needs:
                time_left = "-"
            elif secs_left is None:
                time_left = "Shown after the first delivery"
            else:
                mins = round(secs_left / 60)
                time_left = f"About {mins // 60} h {mins % 60:02} min without breaks, at the pace of this run"
            texts = {
                "Now": f"{p.step} ({minutes(now - p.step_since)})" if p.running
                else f"{p.result} Last step: {p.step}",
                "Trip": p.trip or "-",
                "Hold": p.hold or "-",
                "Site": f"{p.site}, {p.percent:.1f}% complete" if p.site else "-",
                "Still needed": (f"{left:,} t, about {-(-left // p.capacity):,} loads: " if p.capacity else "") +
                ", ".join(f"{p.names.get(key, key)} {qty:,}" for key, qty in needs) if needs else "-",
                "Time left": time_left,
                "This run": f"{p.deliveries} deliveries, {p.delivered:,} t, "
                            f"{minutes((now if p.running else p.ended) - p.started)} min",
            }
            for name, text in texts.items():
                if self.progress_vars[name].get() != text:
                    self.progress_vars[name].set(text)

        new = [entry for entry in list(self.ap.construction.activity) if entry[0] > self._last_activity]
        if new:
            at_end = self.activity_list.yview()[1] >= 1.0  # Do not move the list while the user reads older lines
            for number, when, text in new:
                self.activity_list.insert(tk.END, f"{when}  {text}")
                self._last_activity = number
            extra = self.activity_list.size() - 300
            if extra > 0:
                self.activity_list.delete(0, extra - 1)
            if at_end:
                self.activity_list.yview(tk.END)

    def apply_assist_options(self):
        """ Takes effect at the next market search, also while the assist is running. """
        self.ap.config["Construction_DockByHand"] = self.dock_by_hand_var.get()
        self.ap.config["Construction_PlanetPorts"] = self.planet_ports_var.get()

    def apply_assist_settings(self) -> bool:
        """ Copy the Construction Assist settings to the config. They are kept by 'Save All Settings'. """
        limits = {"Construction_MaxDistance": (1, 500), "Construction_MaxArrivalLS": (1, 1000000),
                  "Construction_MaxDaysAgo": (1, 365), "Construction_GalBookmarkNumber": (0, 1000)}
        values = {}
        for key, var in self.assist_settings.items():
            value = var.get().strip()
            if key in limits:
                low, high = limits[key]
                if not value.isdecimal() or not low <= int(value) <= high:
                    self.show_assist_status(f"{key.split('_')[1]} must be a whole number from {low} to {high}.")
                    return False
                value = int(value)
            values[key] = value
        self.ap.config.update(values)
        self.apply_assist_options()
        return True

    def show_assist_status(self, text: str):
        self.assist_status.config(text=text)
        if text:
            self.ap_ckb('log', text)

    def get_assist_site(self) -> dict | None:
        """ The selected construction site, or the only unfinished one. """
        selected = self.get_selected_waypoint()
        const_sites = read_json_file(self._filepath)
        if not const_sites:
            self.show_assist_status("No construction sites recorded. Dock at the site once to record it.")
            return None

        if selected is not None:
            site = const_sites.get(str(selected.market_id.get()))
            if site is not None:
                return site
        sites = [site for site in const_sites.values() if not site.get('ConstructionComplete')]
        if len(sites) == 1:
            return sites[0]
        self.show_assist_status("Click 'Open' and select a construction site.")
        return None

    def prepare_construction_assist(self) -> int | None:
        """ Apply the settings and return the market ID of the site to haul to, or None if not ready. """
        self.show_assist_status("")
        if not self.apply_assist_settings():
            return None
        site = self.get_assist_site()
        if site:
            self.assist_views.select(self.progress_frame)
        return site['MarketID'] if site else None

    def find_markets(self):
        """ Search for markets in the background, so the window stays responsive. """
        self.show_assist_status("")
        if not self.apply_assist_settings():
            return
        site = self.get_assist_site()
        if site is None:
            return
        needs = get_needs(site)
        if not needs:
            self.show_assist_status("The site has everything it needs.")
            return

        self._market_search = None
        self.assist_views.select(self.markets_frame)

        def search():
            try:
                markets = self.ap.construction.find_markets(site['SystemName'], needs)
                free = self.ap.jn.ship_state()['cargo_capacity'] or 0
                self._market_search = (rank_markets(markets, needs, free), None)
            except MarketSearchError as e:
                self._market_search = ([], str(e))
            except Exception as e:
                logger.exception("Market search failed")
                self._market_search = ([], f"Market search failed: {e}")

        self.find_button.config(state="disabled")
        self.assist_status.config(text="Searching...")
        threading.Thread(target=search, daemon=True).start()
        self.frame.after(200, self.check_market_search)

    def check_market_search(self):
        if self._market_search is None:
            self.frame.after(200, self.check_market_search)
            return

        ranked, error = self._market_search
        self.find_button.config(state="normal")
        self.markets_tree.delete(*self.markets_tree.get_children())
        for market, plan in ranked[:50]:
            self.markets_tree.insert('', 'end', values=(
                market.station, market.system, round(market.distance), round(market.arrival), sum(plan.values()),
                ", ".join(f"{qty} {key}" for key, qty in plan.items())))
        self.show_assist_status(error or f"{len(ranked)} markets found.")

    def create_commodity_list(self, parent):
        frame = ttk.Frame(parent)
        frame.pack(fill="both", expand=True)

        columns = ("name", "required", "provided", "need", "on_fleetcarrier", "to_buy")
        tree = ttk.Treeview(frame, columns=columns, show="headings", height=6)
        tree.heading("name", text="Name")
        tree.column("name", width=150)
        tree.heading("required", text="Required")
        tree.column("required", width=70, anchor=tk.W)
        tree.heading("provided", text="Provided")
        tree.column("provided", width=70, anchor=tk.W)
        tree.heading("need", text="Need")
        tree.column("need", width=70, anchor=tk.W)
        tree.heading("on_fleetcarrier", text="On FleetCarrier")
        tree.column("on_fleetcarrier", width=70, anchor=tk.W)
        tree.heading("to_buy", text="To Buy")
        tree.column("to_buy", width=70, anchor=tk.W)
        tree.pack(side="left", fill="both", expand=True)

        return tree

    def load_const_file(self):
        self.load_fleetcarrier_file()

        ret = self.load_const_file2()
        if ret:
            self.populate_tk_construction()
            self.populate_commodities()
            self.populate_tk_commodities()
            self.update_ui()
            self.save_button.config(state="normal")

    def load_const_file2(self):
        if not os.path.exists(self._filepath):
            return False

        try:
            # Load the waypoint file in the Waypoint system, and editor
            s = read_json_file(self._filepath)
            if s:
                self.const_sites = s
                return True
        except json.JSONDecodeError:
            messagebox.showerror("Error", f"Invalid JSON file: {self._filepath}")
        except Exception as e:
            messagebox.showerror("Error", f"Failed to load construction file: {e}")

    def load_fleetcarrier_file(self):
        """ Load the fleet carrier commodity data. """
        parser = FleetCarrierMonitorDataParser()
        parser.file_path = r"C:\Users\shuttle\AppData\Local\EDMarketConnector\plugins\fleetcarriermonitor\FleetCarrier.V2V-65W.json"
        parser.get_fleetcarrier_data()
        if parser.current_data:
            self._fleetcarrier_cargo = parser.get_consolidated_cargo_dict()

    def delete_waypoint(self):
        selected_item = self.waypoints_tree.selection()
        if selected_item:
            for item in selected_item:
                index = self.waypoints_tree.index(item)
                del self.tk_const_sites.sites[index]
            self.update_const_site_list()

    def save_const_file(self):

        # Add global shopping list and waypoints
        waypoints_to_save = self.convert_to_raw_waypoints()

        write_json_file(waypoints_to_save, self._filepath)
        # read_json_file(self._filepath)

    def populate_tk_construction(self):
        self.tk_const_sites = ConstructionSites()

        for key, value in self.const_sites.items():
            cs = TkConstructionSite()
            cs.system_name.set(value.get('SystemName', ''))
            cs.station_name.set(value.get('StationName', ''))

            name = value.get('StationName', '')
            if 'Orbital Construction Site: '.upper() in name.upper():
                name = right(name, len(name) - len('Orbital Construction Site: '))
            if 'Planetary Construction Site: '.upper() in name.upper():
                name = right(name, len(name) - len('Planetary Construction Site: '))
            cs.station_display_name.set(name)
            cs.market_id.set(value.get('MarketID', 0))

            cs.include.set(value.get('Include', True))
            cs.construction_progress.set(value.get('ConstructionProgress', 0.0))
            cs.construction_complete.set(value.get('ConstructionComplete', False))
            cs.construction_failed.set(value.get('ConstructionFailed', False))

            cs.commodities = []
            for item in value.get('ResourcesRequired', []):
                cs.commodities.append(TkCommodity(item['Name'],
                                                  item['Name_Localised'],
                                                  item['RequiredAmount'],
                                                  item['ProvidedAmount'],
                                                  item['RequiredAmount'] - item['ProvidedAmount'],
                                                  item['Payment']))

            self.tk_const_sites.sites.append(cs)

    def populate_commodities(self):
        self.commodities: dict[str, CommodityDict] = {}

        for key, value in self.const_sites.items():
            if value.get('Include', True):
                res_required = get_resources_required_dict(self.const_sites, key)
                for name_loc, item in res_required.items():
                    # Find if the item is in the Fleet Carrier
                    fc_qty = 0
                    if self._fleetcarrier_cargo:
                        if name_loc in self._fleetcarrier_cargo:
                            fc_qty = self._fleetcarrier_cargo[name_loc]['qty']

                    if name_loc in self.commodities:
                        com = self.commodities[name_loc]
                        com['required_amount'] = com['required_amount'] + item['required_amount']
                        com['provided_amount'] = com['provided_amount'] + item['provided_amount']
                        com['need'] = com['required_amount'] - com['provided_amount']
                        com['to_buy'] = com['need'] - com['on_fleet_carrier']
                    else:
                        self.commodities[name_loc] = CommodityDict(name=item["name"],
                                                                   name_localised=item["name_localised"],
                                                                   required_amount=item["required_amount"],
                                                                   provided_amount=item["provided_amount"],
                                                                   payment=item["payment"],
                                                                   need=item['required_amount'] - item['provided_amount'],
                                                                   on_fleet_carrier=fc_qty,
                                                                   to_buy=item['required_amount'] - item['provided_amount'] - fc_qty)

    def populate_tk_commodities(self):
        self.tk_commodities = []

        for key, item in self.commodities.items():
            self.tk_commodities.append(TkCommodity(name=item['name'],
                                                   name_localised=item['name_localised'],
                                                   required=item['required_amount'],
                                                   provided=item['provided_amount'],
                                                   need=item['need'],
                                                   payment=item['payment'],
                                                   on_fleetcarrier=item['on_fleet_carrier'],
                                                   to_buy=item['to_buy']))

    def convert_to_raw_waypoints(self):
        raw_waypoints = {}

        # Waypoints
        for wp in self.tk_const_sites.sites:
            raw_wp = {
                'SystemName': wp.system_name.get(),
                'StationName': wp.station_name.get(),
                'MarketID': wp.market_id.get(),
                'Include': wp.include.get(),
                'ConstructionProgress': wp.construction_progress.get(),
                'ConstructionComplete': wp.construction_complete.get(),
                'ConstructionFailed': wp.construction_failed.get(),
                'ResourcesRequired': []
            }
            for item in wp.commodities:
                item_dic = {
                    'Name': item.name.get(),
                    'Name_Localised': item.name_localised.get(),
                    'RequiredAmount': item.required.get(),
                    'ProvidedAmount': item.provided.get(),
                    'Payment': item.payment.get()
                }
                raw_wp['ResourcesRequired'].append(item_dic)

            raw_waypoints[wp.market_id.get()] = raw_wp

        return raw_waypoints

    def update_ui(self):
        self.update_const_site_list()
        self.populate_commodities()
        self.populate_tk_commodities()
        self.update_commodity_tree()

    def update_const_site_list(self):
        # Clear existing items
        for item in self.waypoints_tree.get_children():
            self.waypoints_tree.delete(item)

        # Add new items
        # for i, wp in enumerate(self.const_sites.sites):
        for wp in self.tk_const_sites.sites:
            self.waypoints_tree.insert('', 'end', values=(
                "✓" if wp.include.get() else "",
                wp.system_name.get(),
                wp.station_display_name.get(),
                f"{round(wp.construction_progress.get() * 100, None)}%"
            ))

    def on_tree_click(self, event):
        region = self.waypoints_tree.identify("region", event.x, event.y)
        if region != "cell":
            return

        column = self.waypoints_tree.identify_column(event.x)
        column_index = int(column.replace('#', '')) - 1

        item_id = self.waypoints_tree.identify_row(event.y)
        if not item_id:
            return

        item_index = self.waypoints_tree.index(item_id)
        wp = self.tk_const_sites.sites[item_index]

        if column_index == 0:  # Include column
            wp.include.set(not wp.include.get())

            inc = wp.include.get()
            mkt_id = wp.market_id.get()
            market = self.const_sites[str(mkt_id)]
            market['Include'] = inc

            # self.update_waypoints_list()
            # self.update_commodity_tree()
            self.update_ui()

    def update_commodity_tree(self):
        for item in self.commodities_tree.get_children():
            self.commodities_tree.delete(item)

        for item in self.tk_commodities:
            if item.need.get() > 0:
                self.commodities_tree.insert('', 'end', values=(
                    item.name_localised.get(),
                    item.required.get(),
                    item.provided.get(),
                    item.need.get(),
                    item.on_fleetcarrier.get(),
                    item.to_buy.get(),
                ))

    def get_selected_waypoint(self):
        selected_item = self.waypoints_tree.selection()
        if selected_item:
            index = self.waypoints_tree.index(selected_item[0])
            return self.tk_const_sites.sites[index]
        return None


def write_json_file(data, filepath: str):
    #  TODO - move to separate class/file
    # Note: No file existence check - allow creating new config files on first run
    if data is None:
        return False
    try:
        with open(filepath, "w", encoding='utf-8') as fp:
            json.dump(data, fp, indent=4)
            return True
    except Exception as e:
        logger.warning(f"write_json_file error for filepath '{filepath}':" + str(e))
        return False


def read_json_file(filepath: str):
    #  TODO - move to separate class/file
    if not os.path.exists(filepath):
        return None

    s = None
    try:
        with open(filepath, "r", encoding='utf-8') as fp:
            s = json.load(fp)
    except Exception as e:
        logger.warning(f"read_json_file error for filepath '{filepath}':" + str(e))
    return s


def right(aString, howMany):
    if howMany < 1:
        return ''
    else:
        return aString[-howMany:]


def dummy_cb(msg, body=None):
    pass


def main():
    from ED_AP import EDAutopilot

    #ed_ap = EDAutopilot(cb=None)
    ce = ColonizeEditorTab(None, cb=dummy_cb)  # False = Horizons
    ce.load_const_file()


if __name__ == "__main__":
    main()
