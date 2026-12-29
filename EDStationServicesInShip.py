from __future__ import annotations
from difflib import SequenceMatcher
import json
import os
from copy import copy

import cv2

from EDJournal import StationType
from MarketParser import MarketParser
from StatusParser import StatusParser
from time import sleep
from EDlogger import logger
from Screen_Regions import Quad, load_calibrated_regions, get_centred_image

"""
File:StationServicesInShip.py    

Description:
  TBD 

Author: Stumpii
"""


def match_commodity_name(text: str, names: list[str]) -> str:
    """ Match the OCR text of the selected commodity (upper case, no spaces) to one of the names.
    Long names wrap onto two lines in the panel on the right, and only the first line is read (e.g. 'MEDICALDIAGNOSTIC'
    for Medical Diagnostic Equipment). So the text is also compared with the start of each name. On a tie a match of the
    whole name wins, so 'PLATINUM' stays Platinum and not Platinum Alloy.
    @return: The best name, or an empty string if none is close enough.
    """
    def score(name: str) -> tuple[float, float]:
        full = name.upper().replace(' ', '')
        whole = SequenceMatcher(None, full, text).ratio()
        start = SequenceMatcher(None, full[:len(text)], text).ratio() if 10 <= len(text) < len(full) else 0
        return max(whole, start), whole
    scores = {n: score(n) for n in names}
    best = max(scores, key=scores.get, default='')
    best_score = scores.get(best, (0, 0))[0]
    logger.debug(f"Selected commodity reads '{text}', best match '{best}' {best_score:.2f}")
    return best if best_score >= 0.8 else ''


class EDStationServicesInShip:
    """ Handles Station Services In Ship. """
    def __init__(self, ed_ap, screen, keys, cb):
        self.ap = ed_ap
        self.ocr = ed_ap.ocr
        self.locale = self.ap.locale
        self.screen = screen
        self.keys = keys
        self.ap_ckb = cb
        self.passenger_lounge = PassengerLounge(self, self.ap, self.ocr, self.keys, self.screen, self.ap_ckb)
        self.commodities_market = CommoditiesMarket(self, self.ap, self.ocr, self.keys, self.screen, self.ap_ckb)
        self.status_parser = StatusParser()
        self.market_parser = MarketParser()
        # The rect is top left x, y, and bottom right x, y in fraction of screen resolution
        self.reg = {'commodities_market': {'rect': [0.0, 0.0, 0.25, 0.25]},
                    'station_services': {'rect': [0.10, 0.10, 0.90, 0.85]},
                    'connected_to': {'rect': [0.0, 0.0, 0.25, 0.1]},
                    'title': {'rect': [0.0, 0.0, 1.0, 1.0]},
                    'commodity_column': {'rect': [0.0, 0.0, 1.0, 1.0]},
                    'buy_qty_box': {'rect': [0.0, 0.0, 1.0, 1.0]},
                    'sell_qty_box': {'rect': [0.0, 0.0, 1.0, 1.0]},
                    'commodity_name': {'rect': [0.0, 0.0, 1.0, 1.0]},
                    }

        # Load custom regions from file
        load_calibrated_regions('EDStationServicesInShip', self.reg)

    def goto_station_services(self) -> bool:
        """ Goto Station Services. """
        # Go to cockpit view
        self.ap.ship_control.goto_cockpit_view()

        self.keys.send("UI_Up", repeat=3)  # go to very top (refuel line)
        self.keys.send("UI_Down")  # station services
        self.keys.send("UI_Select")  # station services

        if self.ap.debug_overlay:
            stn_svcs = Quad.from_rect(self.reg['station_services']['rect'])
            self.ap.overlay.overlay_quad_pct('stn_svcs', stn_svcs, (0, 255, 0), 2, 5)
            self.ap.overlay.overlay_paint()

        # Wait for screen to appear
        res = self.ocr.wait_for_text(self.ap, [self.locale["STN_SVCS_CONNECTED_TO"]], self.reg['connected_to'], timeout=15)

        # Store image
        # image = self.screen.get_screen_rect_pct(scl_reg['rect'])
        # cv2.imwrite(f'test/station-services/station-services.png', image)

        # Return OCR result.
        return res

    def goto_construction_services(self) -> bool:
        """ Goto Construction Services. This is for an Orbital Construction Site. """
        # Go to cockpit view
        self.ap.ship_control.goto_cockpit_view()

        self.keys.send("UI_Up", repeat=3)  # go to very top (refuel line)
        self.keys.send("UI_Down")  # station services
        self.keys.send("UI_Select")  # station services

        # TODO - replace with OCR from OCR branch?
        sleep(3)  # wait for new menu to finish rendering

        return True

    def determine_commodities_location(self) -> str:
        """ Get the services layout as the layout may be different per station.
        There is probably a better way to do this!
        @return: The string of the positions (i.e. RRD for Right-Right-Down).
        """
        station_type = self.ap.jn.ship_state()['exp_station_type']
        # CONNECTED TO menu is different between stations and fleet carriers
        if station_type == StationType.FleetCarrier:
            # Fleet Carrier COMMODITIES MARKET location top right, with:
            # uni cart, redemption, tritium depot, shipyard, crew lounge
            return "RR"

        elif station_type == StationType.SquadronCarrier:
            # Fleet Carrier COMMODITIES MARKET location top right, with:
            # uni cart, redemption, tritium depot, shipyard, crew lounge
            return "RD"

        elif station_type == StationType.Outpost:
            # Outpost COMMODITIES MARKET location in middle column
            return "R"

        else:
            # Orbital station COMMODITIES MARKET location bottom left
            return "D"

    def goto_commodities_market(self) -> bool:
        """ Go to the COMMODITIES market. """
        # Go down to station services
        res = self.goto_station_services()
        if not res:
            return False

        # Try to determine commodities button on the services screen. Have seen it below Mission Board and too
        # right of the mission board.
        res = self.determine_commodities_location()
        if res == "":
            logger.warning("Unable to find COMMODITIES MARKET button on Station Services screen.")
            return False

        self.ap_ckb('log+vce', "Connecting to commodities market.")

        # Select Mission Board
        if res == "RR":
            # Fleet Carrier COMMODITIES MARKET location top right, with:
            # uni cart, redemption, tritium depot, shipyard, crew lounge
            self.keys.send('UI_Right', repeat=2)
            self.keys.send('UI_Select')  # Select Commodities

        elif res == "RD":
            # Squadron Fleet Carrier COMMODITIES MARKET location right and one down
            self.keys.send('UI_Right')
            self.keys.send('UI_Down')
            self.keys.send('UI_Select')  # Select Commodities

        elif res == "R":
            # Outpost COMMODITIES MARKET location in middle column
            self.keys.send('UI_Right')
            self.keys.send('UI_Select')  # Select Commodities

        elif res == "D":
            # Orbital station COMMODITIES MARKET location bottom left
            self.keys.send('UI_Down')
            self.keys.send('UI_Select')  # Select Commodities

        if self.ap.debug_overlay:
            mkt = Quad.from_rect(self.reg['commodities_market']['rect'])
            self.ap.overlay.overlay_quad_pct('commodities_market', mkt, (0, 255, 0), 2, 5)
            self.ap.overlay.overlay_paint()

        # Wait for screen to appear
        res = self.ocr.wait_for_text(self.ap, [self.locale["COMMODITIES_MARKET"]], self.reg['title'], timeout=15)
        return res

    @staticmethod
    def sell_to_colonisation_ship(ap):
        """ Sell all cargo to a colonisation/construction ship.
        """
        ap.keys.send('UI_Left', repeat=3)  # Go to table
        ap.keys.send('UI_Down', hold=2)  # Go to bottom
        ap.keys.send('UI_Up')  # Select RESET/CONFIRM TRANSFER/TRANSFER ALL
        ap.keys.send('UI_Left', repeat=2)  # Go to RESET
        ap.keys.send('UI_Right', repeat=2)  # Go to TRANSFER ALL
        ap.keys.send('UI_Select')  # Select TRANSFER ALL
        sleep(0.5)

        ap.keys.send('UI_Left')  # Go to CONFIRM TRANSFER
        ap.keys.send('UI_Select')  # Select CONFIRM TRANSFER
        sleep(2)

        ap.keys.send('UI_Down')  # Go to EXIT
        ap.keys.send('UI_Select')  # Select EXIT

        sleep(2)  # give time to popdown menu


class PassengerLounge:
    def __init__(self, station_services_in_ship: EDStationServicesInShip, ed_ap, ocr, keys, screen, cb):
        self.parent = station_services_in_ship
        self.ap = ed_ap
        self.ocr = ocr
        self.keys = keys
        self.screen = screen
        self.ap_ckb = cb

        # The rect is top left x, y, and bottom right x, y in fraction of screen resolution
        # Nav Panel region covers the entire navigation panel.
        self.reg = {'no_cmpl_missions': {'rect': [0.47, 0.77, 0.675, 0.85]},
                    'mission_dest_col': {'rect': [0.47, 0.41, 0.64, 0.85]},
                    'complete_mission_col': {'rect': [0.47, 0.22, 0.675, 0.85]}}

        self.no_cmpl_missions_row_width = 384  # Buy/sell item width in pixels at 1920x1080
        self.no_cmpl_missions_row_height = 70  # Buy/sell item height in pixels at 1920x1080
        self.mission_dest_row_width = 326  # Buy/sell item width in pixels at 1920x1080
        self.mission_dest_row_height = 70  # Buy/sell item height in pixels at 1920x1080
        self.complete_mission_row_width = 384  # Buy/sell item width in pixels at 1920x1080
        self.complete_mission_row_height = 70  # Buy/sell item height in pixels at 1920x1080


class CommoditiesMarket:
    def __init__(self, station_services_in_ship: EDStationServicesInShip, ed_ap, ocr, keys, screen, cb):
        self.parent = station_services_in_ship
        self.ap = ed_ap
        self.ocr = ocr
        self.keys = keys
        self.screen = screen
        self.ap_ckb = cb

        self.market_parser = MarketParser()
        # The reg rect is top left x, y, and bottom right x, y in fraction of screen resolution at 1920x1080
        self.reg = {'cargo_col': {'rect': [0.13, 0.227, 0.19, 0.90]},
                    'commodity_name_col': {'rect': [0.19, 0.227, 0.41, 0.90]},
                    'supply_demand_col': {'rect': [0.42, 0.227, 0.49, 0.90]}}
        self.commodity_row_width = 422  # Buy/sell item width in pixels at 1920x1080
        self.commodity_row_height = 35  # Buy/sell item height in pixels at 1920x1080

    def select_buy(self, keys) -> bool:
        """ Select Buy. Assumes on Commodities Market screen. """

        # Select Buy
        keys.send("UI_Left", repeat=2)
        keys.send("UI_Up", repeat=4)

        keys.send("UI_Select")  # Select Buy

        sleep(0.5)  # give time to bring up list
        keys.send('UI_Right')  # Go to top of commodities list
        return True

    def select_sell(self, keys) -> bool:
        """ Select Buy. Assumes on Commodities Market screen. """

        # Select Buy
        keys.send("UI_Left", repeat=2)
        keys.send("UI_Up", repeat=4)

        keys.send("UI_Down")
        keys.send("UI_Select")  # Select Sell

        sleep(0.5)  # give time to bring up list
        keys.send('UI_Right')  # Go to top of commodities list
        return True

    def read_market_text(self, left: int, top: int, right: int, bottom: int) -> str:
        """ Read text from the commodities market screen.
        The position is in pixels at 1920x1080. The game keeps that shape in the middle of wider or taller screens. """
        image = get_centred_image(self.ap.scr, left, top, right, bottom)
        return "".join(self.ocr.image_simple_ocr(image) or []).upper().replace(' ', '')

    def read_selected_commodity(self, names: list[str]) -> str:
        """ Get the name of the highlighted commodity, which is shown at the top of the panel on the right.
        @param names: All names that can be in the list, to not confuse similar names.
        @return: One of the names, or an empty string if it cannot be read.
        """
        text = self.read_market_text(1372, 200, 1825, 237)
        return match_commodity_name(text, names)

    def select_commodity(self, keys, name: str, index: int, names: list[str]) -> bool:
        """ Highlight a commodity in the list and check on screen that it is the right one.
        @param index: The position in the full list. It does not apply if a filter hides some of the list.
        """
        sleep(0.5)
        selected = self.read_selected_commodity(names)
        if selected == name:
            return True
        if selected != names[0]:
            keys.send('UI_Up', hold=5.0)  # go up to top of list
            sleep(0.5)
            selected = self.read_selected_commodity(names)

        # If the list starts as expected it is most likely complete, so go straight to the position
        if selected == names[0] and index > 0:
            keys.send('UI_Down', hold=0.05, repeat=index)
            sleep(0.5)
            if self.read_selected_commodity(names) == name:
                return True
            keys.send('UI_Up', hold=5.0)  # go up to top of list
            sleep(0.5)
            selected = self.read_selected_commodity(names)

        # Some rows are hidden by a filter, so look at each row
        self.ap_ckb('log', f"{name} is not at the expected position, looking through the list.")
        previous = None
        for _ in range(index + 1):  # A filter only removes rows, so it cannot be further down
            if selected == name:
                return True
            if selected and selected == previous:
                break  # End of the list
            previous = selected
            keys.send('UI_Down', hold=0.05)
            sleep(0.3)
            selected = self.read_selected_commodity(names)
        self.ap_ckb('log', f"{name} is not in the list. Is it hidden by a filter in the commodities market?")
        return False

    def buy_commodity(self, keys, name: str, qty: int, free_cargo: int, check: bool = False) -> tuple[bool, int]:
        """ Buy qty of commodity. If qty >= 9999 then buy as much as possible.
        Assumed to be in the commodities buy screen in the list.
        @param check: Check on screen that the right commodity is selected, and do not buy if it is not. """

        # If we are updating requirement count, me might have all the qty we need
        if qty <= 0:
            return False, 0

        # Determine if station sells the commodity!
        self.market_parser.get_market_data()
        if not self.market_parser.can_buy_item(name):
            self.ap_ckb('log+vce', f"'{name}' is not sold or has no stock at {self.market_parser.get_market_name()}.")
            logger.debug(f"Item '{name}' is not sold or has no stock at {self.market_parser.get_market_name()}.")
            return False, 0

        # Find commodity in market and return the index
        index = -1
        stock = 0
        buyable_items = self.market_parser.get_buyable_items()
        if buyable_items is not None:
            for i, value in enumerate(buyable_items):
                if value['Name_Localised'].upper() == name.upper():
                    index = i
                    stock = value['Stock']
                    logger.debug(f"Execute trade: Buy {name} (want {qty} of {stock} avail.) at position {index + 1}.")
                    break

        # Actual qty we can sell
        act_qty = min(qty, stock, free_cargo)

        # See if we buy all and if so, remove the item to update the list, as the item will be removed
        # from the commodities screen, but the market.json will not be updated.
        buy_all = act_qty == stock
        if buy_all:
            for i, value in enumerate(self.market_parser.current_data['Items']):
                if value['Name_Localised'].upper() == name.upper():
                    # Set the stock bracket to 0, so it does not get included in available commodities list.
                    self.market_parser.current_data['Items'][i]['StockBracket'] = 0

        if index > -1:
            if check:
                if not self.select_commodity(keys, name, index, [i['Name_Localised'] for i in buyable_items]):
                    return False, 0
            else:
                keys.send('UI_Up', hold=5.0)  # go up to top of list
                sleep(1.0)
                keys.send('UI_Down', hold=0.05, repeat=index)  # go down # of times user specified

            # # Get the goods panel image
            # goods_panel = self.capture_goods_panel()
            # if goods_panel is None:
            #     return False, 0
            #
            # # Find the selected item/menu (solid orange)
            # img_selected, quad = self.ocr.get_highlighted_item_in_image(goods_panel,
            #                                                             self.parent.sub_reg_size['commodity_name']['width'],
            #                                                             self.parent.sub_reg_size['commodity_name']['height'])
            # # Check if end of list.
            # if img_selected is None:
            #     # logger.debug(f"Off end of list. Did not find '{dst_name}' in list.")
            #     return False, 0
            #
            # if self.ap.debug_overlay:
            #     # Scale the selected item down to the scale of the tab bar
            #     loc_pnl_quad = Quad.from_rect(self.parent.sub_reg['location_panel']['rect'])
            #
            #     # Overlay OCR result
            #     self.ap.overlay.overlay_quad_pix('nav_panel_item', q_out, (0, 255, 0), 2)
            #     self.ap.overlay.overlay_paint()
            #
            #     # OCR the selected item
            #     sim_match = 0.8  # Similarity match 0.0 - 1.0 for 0% - 100%)
            #     ocr_textlist = self.ocr.image_simple_ocr(img_selected)
            #     if ocr_textlist is not None:
            #         if self.ap.debug_overlay:
            #             # Overlay OCR result
            #             self.ap.overlay.overlay_floating_text('nav_panel_item_text', f'{str(ocr_textlist)}',
            #                                                   q_out.left, q_out.top - 25, (0, 255, 0))
            #             self.ap.overlay.overlay_paint()

            sleep(0.75)
            keys.send('UI_Select')  # Select that commodity

            if self.ap.debug_overlay:
                q = Quad.from_rect(self.parent.reg['buy_qty_box']['rect'])
                self.ap.overlay.overlay_quad_pct('buy_qty_box', q, (0, 255, 0), 2, 5)
                self.ap.overlay.overlay_paint()

            sleep(0.5)  # give time to popup
            keys.send('UI_Up', repeat=2)  # go up to quantity to buy (may not default to this)
            # Log the planned quantity
            self.ap_ckb('log+vce', f"Buying {act_qty} units of {name}.")
            logger.info(f"Attempting to buy {act_qty} units of {name}")
            # Increment count
            if qty >= 9999 or qty >= stock or qty >= free_cargo:
                keys.send("UI_Right", hold=4)
            else:
                keys.send("UI_Right", hold=0.04, repeat=act_qty)
            keys.send('UI_Down')
            keys.send('UI_Select')  # Select Buy
            sleep(0.5)
            # keys.send('UI_Back')  # Back to commodities list

        return True, act_qty

    def sell_commodity(self, keys, name: str, qty: int, cargo_parser) -> tuple[bool, int]:
        """ Sell qty of commodity. If qty >= 9999 then sell as much as possible.
        Assumed to be in the commodities sell screen in the list.
        @param keys: Keys class for sending keystrokes.
        @param name: Name of the commodity.
        @param qty: Quantity to sell.
        @param cargo_parser: Current cargo to check if rare or demand=1 items exist in hold.
        @return: Sale successful (T/F) and Qty.
        """

        # If we are updating requirement count, me might have sold all we have
        if qty <= 0:
            return False, 0



        # Determine if station buys the commodity!
        self.market_parser.get_market_data()
        if not self.market_parser.can_sell_item(name):
            self.ap_ckb('log+vce', f"'{name}' is not bought at {self.market_parser.get_market_name()}.")
            logger.debug(f"Item '{name}' is not bought at {self.market_parser.get_market_name()}.")
            return False, 0

        # Find commodity in market and return the index
        index = -1
        demand = 0
        sellable_items = self.market_parser.get_sellable_items(cargo_parser)
        if sellable_items is not None:
            for i, value in enumerate(sellable_items):
                if value['Name_Localised'].upper() == name.upper():
                    index = i
                    demand = value['Demand']
                    logger.debug(f"Execute trade: Sell {name} ({qty} of {demand} demanded) at position {index + 1}.")
                    break

        # Check how many of the item do we have.
        qty_in_cargo = 9999
        if cargo_parser.get_item(name) is not None:
            cargo_item = cargo_parser.get_item(name)
            qty_in_cargo = cargo_item['Count']

        # Qty we can sell. Unlike buying, we can sell more than the demand
        # But maybe not at all stations!
        act_qty = min(qty, qty_in_cargo)

        if index > -1:
            keys.send('UI_Up', hold=5.0)  # go up to top of list
            sleep(1.0)
            keys.send('UI_Down', hold=0.05, repeat=index)  # go down # of times user specified

            sleep(0.75)
            keys.send('UI_Select')  # Select that commodity

            if self.ap.debug_overlay:
                q = Quad.from_rect(self.parent.reg['sell_qty_box']['rect'])
                self.ap.overlay.overlay_quad_pct('sell_qty_box', q, (0, 255, 0), 2, 5)
                self.ap.overlay.overlay_paint()

            sleep(0.5)  # give time for popup
            keys.send('UI_Up', repeat=2)  # make sure at top

            # Sell all if quantity is 9999 or if we are selling
            if act_qty >= 9999 or qty_in_cargo <= act_qty:
                self.ap_ckb('log+vce', f"Selling all our units of {name}.")
                logger.info(f"Attempting to sell all our units of {name}")
                keys.send("UI_Right", hold=4)
            else:
                self.ap_ckb('log+vce', f"Selling {act_qty} units of {name}.")
                logger.info(f"Attempting to sell {act_qty} units of {name}")
                keys.send('UI_Left', hold=4.0)  # Clear quantity to 0
                keys.send("UI_Right", hold=0.04, repeat=act_qty)

            keys.send('UI_Down')  # Down to the Sell button (already assume sell all)
            keys.send('UI_Select')  # Select to Sell all
            sleep(0.5)
            # keys.send('UI_Back')  # Back to commodities list

        return True, act_qty

    def capture_goods_panel(self):
        """ Get the location panel from within the nav panel.
        Returns an image, or None.
        """
        # Scale the regions based on the target resolution.
        region = self.parent.reg['commodity_column']
        img = self.ocr.capture_region_pct(region)
        if img is None:
            return False

        if self.ap.debug_overlay:
            # Offset to match the nav panel offset
            q = Quad.from_rect(self.parent.reg['commodity_column']['rect'])
            self.ap.overlay.overlay_quad_pix('capture_goods_panel', q, (0, 255, 0), 2, 5)
            self.ap.overlay.overlay_paint()

        return img


def dummy_cb(msg, body=None):
    pass


# Usage Example
if __name__ == "__main__":
    from ED_AP import EDAutopilot
    test_ed_ap = EDAutopilot(cb=dummy_cb)
    test_ed_ap.keys.activate_window = True
    svcs = EDStationServicesInShip(test_ed_ap, test_ed_ap.scr, test_ed_ap.keys, test_ed_ap.ap_ckb)
    # svcs.goto_station_services()
    # svcs.goto_commodities_market()

    while 1:
        load_calibrated_regions('EDStationServicesInShip', svcs.reg)

        for key, value in svcs.reg.items():
            commodities_market = Quad.from_rect(svcs.reg[key]['rect'])
            test_ed_ap.overlay.overlay_quad_pct(key, commodities_market, (0, 255, 0), 2, 7)

        # commodities_market = Quad.from_rect(svcs.reg['commodities_market']['rect'])
        # test_ed_ap.overlay.overlay_quad_pct('commodities_market', commodities_market, (0, 255, 0), 2, 7)
        #
        # commodity_column = Quad.from_rect(svcs.reg['commodity_column']['rect'])
        # test_ed_ap.overlay.overlay_quad_pct('commodity_column', commodity_column, (0, 255, 0), 2, 7)
        #
        # buy_qty_box = Quad.from_rect(svcs.reg['buy_qty_box']['rect'])
        # test_ed_ap.overlay.overlay_quad_pct('buy_qty_box', buy_qty_box, (0, 255, 0), 2, 7)

        test_ed_ap.overlay.overlay_paint()

        sleep(0.5)
