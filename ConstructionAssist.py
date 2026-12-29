from __future__ import annotations

import calendar
import json
import math
import os
import re
import time
from collections import deque
from dataclasses import asdict, dataclass, field, replace
from time import sleep
from urllib.parse import quote

import cv2
import requests

from EDAP_data import FlagsDocked
from EDJournal import StationType, read_construction
from EDlogger import logger
from PlanetLanding import PlanetLanding, PlanetLandingError

"""
File: ConstructionAssist.py

Description:
  Hauls commodities to an orbital construction site until it is complete. Markets are found with the
  Ardent Insight API (https://github.com/iaincollins/ardent-api) or Spansh (https://spansh.co.uk), which are fed by
  EDDN. If one does not work, the other is used.

  What is still needed is always taken from the ColonisationConstructionDepot journal event, never from a
  running count, and each purchase and delivery is confirmed with Cargo.json.
"""

ARDENT_URL = "https://api.ardent-insight.com/v2"
SPANSH_URL = "https://spansh.co.uk/api"
ARDENT, SPANSH = MARKET_SOURCES = ("Ardent", "Spansh")
CACHE_SECS = 30 * 60
SAVED_MARKETS = './configs/market_cache.json'  # The last good search results, for when the service is down
DOWN_SECS = 5 * 60  # Time to wait before asking a service again that is down
MAX_TRAVEL_TRIES = 3
MAX_BAD_MARKETS = 3
MAX_BUY_TRIES = 3
CHECK_DAYS = 365  # Max age in days of the market data that is good enough to check a station
MIN_CHECK_LOAD = 0.5  # Only check a station if it may have at least this part of a load
MAX_FAILED_CHECKS = 5
RESTOCK_SECS = 2 * 60 * 60  # After this time, expect what we bought to be in stock again
MIN_DELIVERY = 0.1  # Deliver at least this part of a full hold before a check. Less is taken along.
MAX_BUY_STOPS = 3  # Markets to visit before delivering a part-filled hold
MIN_FREE_FRACTION = 0.25  # Deliver once less than this fraction of the hold is free

# Only stations in space. Landing at planetary ports is less reliable.
ORBITAL_STATIONS = {'coriolis', 'orbis', 'ocellus', 'bernal', 'dodec', 'asteroidbase', 'outpost'}
# Ports on planets. Only used with 'Construction_PlanetPorts', see PlanetLanding.py.
PLANET_PORTS = {'craterport', 'crateroutpost'}
# Made only by surface economies, so never sold in space (Elite Dangerous wiki). Without planetary ports the run
# cannot get them.
SURFACE_ONLY = {'cmmcomposite', 'ceramiccomposites'}
# The game's docking computer sometimes hits these. The user can choose to avoid them or to dock there by hand.
# Station types as named by Spansh
SPANSH_TYPES = {'Coriolis Starport': 'coriolis', 'Orbis Starport': 'orbis', 'Ocellus Starport': 'ocellus',
                'Dodec Starport': 'dodec', 'Asteroid base': 'asteroidbase', 'Outpost': 'outpost',
                'Planetary Port': 'craterport', 'Planetary Outpost': 'crateroutpost'}
# Commodities with a different name in the journal than on screen, which is what Spansh uses. See plain_name().
SPANSH_NAMES = {
    'agriculturalmedicines': 'agrimedicines', 'basicnarcotics': 'narcotics',
    'heliostaticfurnaces': 'microbialfurnaces', 'marinesupplies': 'marineequipment',
    'hazardousenvironmentsuits': 'hesuits', 'terrainenrichmentsystems': 'landenrichmentsystems',
    'atmosphericextractors': 'atmosphericprocessors', 'usscargorareartwork': 'rareartwork',
    'unknownartifact': 'thargoidsensor', 'encripteddatastorage': 'encrypteddatastorage',
    'comercialsamples': 'commercialsamples', 'largeexplorationdatacash': 'largesurveydatacache',
    'smallexplorationdatacash': 'smallsurveydatacache', 'mutomimager': 'muonimager',
    'skimercomponents': 'skimmercomponents', 'lowtemperaturediamond': 'lowtempdiamonds',
    'coolinghoses': 'microweavecoolinghoses', 'powergridassembly': 'energygridassembly',
    'powertransferconduits': 'powertransferbus', 'diagnosticsensor': 'hardwarediagnosticsensor',
    'unknownartifact2': 'thargoidprobe', 'ancientrelic': 'guardianrelic', 'ancientorb': 'guardianorb',
    'ancientcasket': 'guardiancasket', 'ancienttablet': 'guardiantablet', 'ancienturn': 'guardianurn',
    'ancienttotem': 'guardiantotem', 'unknownresin': 'thargoidresin',
    'unknownbiologicalmatter': 'thargoidbiologicalmatter', 'unknowntechnologysamples': 'thargoidtechnologysamples',
    'unknownartifact3': 'thargoidlink', 'thargoidtissuesampletype1': 'thargoidcyclopstissuesample',
    'thargoidtissuesampletype2': 'thargoidbasilisktissuesample',
    'thargoidtissuesampletype3': 'thargoidmedusatissuesample',
    'thargoidtissuesampletype4': 'thargoidhydratissuesample', 'm_tissuesample_fluid': 'molluscfluid',
    'm_tissuesample_soft': 'molluscsofttissue', 'm_tissuesample_nerves': 'molluscbraintissue',
    's_tissuesample_cells': 'podcoretissue', 's_tissuesample_surface': 'poddeadtissue',
    's_tissuesample_core': 'podsurfacetissue', 'p_particulatesample': 'anomalyparticles',
    's9_tissuesample_shell': 'podtissue', 'm3_tissuesample_membrane': 'molluscmembrane',
    'm3_tissuesample_mycelium': 'molluscmycelium', 'm3_tissuesample_spores': 'molluscspores',
    's6_tissuesample_mesoglea': 'podmesoglea', 's6_tissuesample_cells': 'podoutertissue',
    's6_tissuesample_coenosarc': 'podshelltissue', 'opal': 'voidopal', 'onionheadc': 'onionheadgammastrain',
    'ancientrelictg': 'unclassifiedrelic', 'thargoidtissuesampletype5': 'thargoidorthrustissuesample',
    'thargoidgeneratortissuesample': 'caustictissuesample', 'unocuppiedescapepod': 'unoccupiedescapepod',
    'thargoidtissuesampletype6': 'thargoidglaivetissuesample',
    'thargoidtissuesampletype7': 'thargoidscythetissuesample', 'thargoidtissuesampletype9a': 'titandeeptissuesample',
    'thargoidtissuesampletype9b': 'titantissuesample', 'thargoidtissuesampletype9c': 'titanpartialtissuesample',
    'thargoidtissuesampletype10a': 'titanmawdeeptissuesample', 'thargoidtissuesampletype10b': 'titanmawtissuesample',
    'thargoidtissuesampletype10c': 'titanmawpartialtissuesample', 'unknownsack': 'protectivemembranescrap',
    'unknownmineral': 'impurespiremineral', 'unknownrefinedmineral': 'semirefinedspiremineral',
    'thargoidtitandrivecomponent': 'titandrivecomponent', 'thargoidcystspecimen': 'cystspecimen',
    'thargoidbonefragments': 'bonefragments', 'thargoidorgansample': 'organsample',
    'curatedcommodity': 'curatedcommoditypackage',
}
RISKY_STATIONS = {'dodec'}
DEFAULT_JUMP_RANGE = 20  # ly, if the range of the ship is not known
DOCK_BY_HAND_SECS = 20 * 60  # Time to wait for the user to dock
PAD_SIZES = {'S': 1, 'M': 2, 'L': 3}

# Defaults for AP.json
CONSTRUCTION_CONFIG = {
    "Construction_MarketSource": ARDENT,  # Where to look for markets first, one of MARKET_SOURCES
    "Construction_SearchSystem": "",  # Search for markets near this system. Blank for the site's system.
    "Construction_MaxDistance": 50,  # Max distance in ly, if no market within one jump of the site has the goods
    "Construction_MaxArrivalLS": 2000,  # Max distance of a market from its star in ls
    "Construction_MaxDaysAgo": 7,  # Max age of the market data in days
    "Construction_GalBookmarkType": "Favorite",  # Galaxy map bookmark of the site
    "Construction_GalBookmarkNumber": 0,  # 0 = find the site by name in the Nav Panel
    "Construction_PlanetPorts": False,  # Experimental: also use ports on planets
    "Construction_AvoidDodec": False,  # Only use Dodec stations if the others need more than one jump
    "Construction_DockByHand": False,  # The user docks where the docking computer may hit the station
    "Construction_ExcludeStations": "",  # Never use these markets, names separated by commas
}


class AssistStop(Exception):
    """ Ends the assist. The message is the reason shown to the user. """


class MarketSearchError(Exception):
    """ The market search failed. """


class MarketServiceDown(MarketSearchError):
    """ The market service cannot be reached or does not work. """


@dataclass(frozen=True)
class ExportQuery:
    """ The limits of a market search. """
    min_volume: int
    max_distance: int
    max_days: int
    pad_size: int
    planet_ports: bool


@dataclass
class Market:
    market_id: int
    station: str
    system: str
    distance: float  # ly from the site, or from the search system if the site's position is not known
    arrival: float  # ls from the star
    stock: dict[str, int] = field(default_factory=dict)
    dock_by_hand: bool = False
    on_planet: bool = False
    risky: bool = False  # The docking computer may hit it
    old: bool = False  # The market data is older than the limit, so the station needs to be checked
    days: float = 0.0  # Age of the market data in days
    position: tuple[float, float, float] | None = None
    pad_size: int = 3


def commodity_key(name: str) -> str:
    """ Common key for a commodity: '$CMMComposite_name;' and 'cmmcomposite' both give 'cmmcomposite'. """
    key = name.strip().lower()
    if key.startswith('$'):
        key = key[1:]
    if key.endswith('_name;'):
        key = key[:-len('_name;')]
    return key


def parse_time(text: str | None) -> float | None:
    """ Seconds since 1970 of a UTC time like '2026-12-20T09:47:19.000Z'. """
    try:
        return calendar.timegm(time.strptime(text[:19], '%Y-%m-%dT%H:%M:%S'))
    except (TypeError, ValueError):
        return None


def plain_name(name: str) -> str:
    """ Only the letters and digits of a name: 'Auto-Fabricators' gives 'autofabricators'. """
    return re.sub(r'[^a-z0-9]', '', name.lower())


def excluded_stations(text: str) -> set[str]:
    """ The station names in the 'Construction_ExcludeStations' setting, in capitals. """
    return {name.strip().upper() for name in (text or '').split(',') if name.strip()}


def display_name(station: str) -> str:
    """ Station name as shown in game. The journal has '$EXT_PANEL_ColonisationShip; Name' for a colonisation ship. """
    prefix = '$EXT_PANEL_ColonisationShip;'
    if station.startswith(prefix):
        return f"System Colonisation Ship {station[len(prefix):].strip()}".strip()
    return station


def get_needs(depot: dict) -> dict[str, int]:
    """ Commodities the construction site still needs. """
    needs = {}
    for item in depot['ResourcesRequired']:
        qty = item['RequiredAmount'] - item['ProvidedAmount']
        if qty > 0:
            needs[commodity_key(item['Name'])] = qty
    return needs


def total_provided(depot: dict) -> int:
    return sum(item['ProvidedAmount'] for item in depot['ResourcesRequired'])


def allocate(to_buy: dict[str, int], stock: dict[str, int], free: int) -> dict[str, int]:
    """ Fill the free cargo space from the stock, largest amounts first. """
    amounts = {key: min(qty, stock.get(key, 0)) for key, qty in to_buy.items()}
    plan = {}
    for key, qty in sorted(amounts.items(), key=lambda x: (-x[1], x[0])):
        qty = min(qty, free)
        if qty > 0:
            plan[key] = qty
            free -= qty
    return plan


def rank_markets(markets: list[Market], to_buy: dict[str, int], free: int, jump_range: float | None = None,
                 avoid_risky: bool = False, check_old: bool = False) -> list[tuple[Market, dict[str, int]]]:
    """ Useful markets and what to buy there, best first. Markets within one jump of the site come first, then best is
    the most units per estimated trip time.
    @param jump_range: How far the ship can jump fully loaded, in ly.
    @param avoid_risky: Use stations that the docking computer may hit only if the others need more than one jump.
    @param check_old: Include stations with old market data that are worth a check: within one jump, not one to avoid,
    and with at least MIN_CHECK_LOAD of a load. Planetary ports are only among the markets if the user allows them.
    """
    jump_range = jump_range or DEFAULT_JUMP_RANGE
    ranked = []
    for market in markets:
        plan = allocate(to_buy, market.stock, free)
        if market.old and not (check_old and market.distance <= jump_range and not (avoid_risky and market.risky)
                               and sum(plan.values()) >= MIN_CHECK_LOAD * min(free, sum(to_buy.values()))):
            continue
        if plan:
            # Rough estimate: docking/trading, jumps both ways and supercruise.
            secs = 600 + 120 * math.ceil(market.distance / jump_range) + 0.1 * market.arrival + 420 * market.on_planet
            ranked.append((sum(plan.values()) / secs, market, plan))
    ranked.sort(key=lambda x: (x[1].distance > jump_range, avoid_risky and x[1].risky, x[1].old, -x[0],
                               x[1].distance))
    return [(market, plan) for _, market, plan in ranked]


class MarketFinder:
    """ Finds markets with the Ardent Insight API or Spansh. """
    def __init__(self, saved_file: str = SAVED_MARKETS):
        self._cache = {}
        self._positions = {}
        self._saved_file = saved_file
        self._down_until = {}  # Source: when to try it again
        self._spansh_names = {}
        self.sources_used = set()  # Sources of the last search
        self.saved_from = None  # Time of the oldest saved result used by the last search, None if all were new

    def _get_position(self, system: str) -> tuple[float, float, float] | None:
        """ Coordinates of a system, or None if they are not known. """
        key = system.upper()
        if key not in self._positions:
            try:
                data = self._request(ARDENT, 'get', f"{ARDENT_URL}/system/name/{quote(system, safe='')}", system)
                self._positions[key] = (data['systemX'], data['systemY'], data['systemZ'])
            except (MarketSearchError, KeyError, TypeError):
                return None  # Only less exact without it
        return self._positions[key]

    def _get_exports(self, system: str, key: str, query: ExportQuery, primary: str) -> list[dict]:
        """ Markets near a system that sell a commodity. Asks the primary source, then the others, then uses the saved
        results. All in the format of Ardent. """
        cache_key = (system.upper(), key, query, primary)
        cached = self._cache.get(cache_key)
        if cached and time.time() - cached[0] < CACHE_SECS:
            self.sources_used.add(cached[2])
            return cached[1]

        requests_by_source = {ARDENT: self._request_ardent, SPANSH: self._request_spansh}
        unknown = None
        for source in sorted(MARKET_SOURCES, key=lambda x: x != primary):
            try:
                data = requests_by_source[source](system, key, query)
            except MarketServiceDown:
                continue
            except MarketSearchError as e:
                unknown = e
                continue
            self._cache[cache_key] = (time.time(), data, source)
            self.sources_used.add(source)
            self._save(system, key, data)
            return data
        if unknown:
            raise unknown
        return self._load_saved(system, key, query)

    def _request_ardent(self, system: str, key: str, query: ExportQuery) -> list[dict]:
        url = f"{ARDENT_URL}/system/name/{quote(system, safe='')}/commodity/name/{quote(key, safe='')}"
        # The nearby search leaves out the system itself, so get that separately
        data = [row for row in self._request(ARDENT, 'get', url, system, params={'maxDaysAgo': query.max_days})
                if (row.get('stock') or 0) >= query.min_volume]
        data += self._request(ARDENT, 'get', f"{url}/nearby/exports", system,
                              params={'minVolume': query.min_volume, 'maxDistance': query.max_distance,
                                      'maxDaysAgo': query.max_days, 'fleetCarriers': 'false'})
        return data

    def _request_spansh(self, system: str, key: str, query: ExportQuery) -> list[dict]:
        if not self._spansh_names:
            names = self._request(SPANSH, 'get', f"{SPANSH_URL}/stations/field_values/commodities", system)['values']
            self._spansh_names = {plain_name(name): name for name in names}
        name = self._spansh_names.get(SPANSH_NAMES.get(key, key))
        if name is None:
            logger.warning(f"Spansh does not know the commodity '{key}'.")
            return []

        def between(low, high):
            return {'value': [str(low), str(high)], 'comparison': '<=>'}
        now = time.time()
        oldest, newest = (time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(x))
                          for x in (now - query.max_days * 24 * 3600, now + 24 * 3600))
        types = {text: kind for text, kind in SPANSH_TYPES.items() if query.planet_ports or kind not in PLANET_PORTS}
        filters = {'distance': {'min': '0', 'max': str(query.max_distance)},
                   'type': {'value': list(types)},
                   'market': [{'name': name, 'supply': between(query.min_volume, 10 ** 10)}],
                   'market_updated_at': between(oldest, newest)}
        if query.pad_size >= PAD_SIZES['L']:
            filters['has_large_pad'] = {'value': True}

        rows = []
        for page in range(4):  # Nearest first
            data = self._request(SPANSH, 'post', f"{SPANSH_URL}/stations/search", system, json={
                'filters': filters, 'sort': [{'distance': {'direction': 'asc'}}], 'size': 50, 'page': page,
                'reference_system': system})
            for x in data['results']:
                stock = next((m.get('supply') for m in x.get('market') or [] if m.get('commodity') == name), 0)
                if x.get('type') not in types or not x.get('market_id'):
                    continue
                pad = 3 if x.get('has_large_pad') else 2 if x.get('medium_pads') else 1
                rows.append({'marketId': x['market_id'], 'stationName': x['name'], 'systemName': x['system_name'],
                             'systemX': x.get('system_x'), 'systemY': x.get('system_y'), 'systemZ': x.get('system_z'),
                             'stationType': types[x['type']], 'maxLandingPadSize': pad,
                             'distanceToArrival': x.get('distance_to_arrival'), 'distance': x.get('distance'),
                             'stock': stock or 0, 'updatedAt': x.get('market_updated_at')})
            if (page + 1) * 50 >= data['count']:
                break
        position = data.get('reference') or {}
        if all(axis in position for axis in 'xyz'):
            self._positions[system.upper()] = (position['x'], position['y'], position['z'])
        return rows

    def _read_saved(self) -> dict:
        try:
            with open(self._saved_file, encoding='utf-8') as f:
                saved = json.load(f)
            return saved if isinstance(saved, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self, system: str, key: str, data: list[dict]):
        """ Keep the last good result of each search on disk. """
        fields = ('marketId', 'stationName', 'systemName', 'systemX', 'systemY', 'systemZ', 'stationType',
                  'maxLandingPadSize', 'distanceToArrival', 'distance', 'stock', 'updatedAt')
        rows = [{name: row.get(name) for name in fields} for row in data
                if (row.get('stationType') or '').lower() in ORBITAL_STATIONS | PLANET_PORTS]
        saved = self._read_saved()
        saved[f"{system.upper()}|{key}"] = {'time': time.time(), 'markets': rows}
        self._write_saved(saved)

    def record_visit(self, market: Market, stock: dict[str, int], site_system: str,
                     left: dict[str, int] | None = None):
        """ Remember what was really for sale. This is better than any search result that is older.
        @param stock: The stock when we arrived.
        @param left: What is left of it after buying. Counts until the station had time to restock.
        """
        saved = self._read_saved()
        saved.setdefault('visits', {})[str(market.market_id)] = {
            'time': time.time(), 'site': site_system.upper(),
            'market': asdict(replace(market, stock=dict(stock), old=False, days=0.0, dock_by_hand=False)),
            'left': dict(stock if left is None else left)}
        self._write_saved(saved)

    def _add_visits(self, markets: dict[int, Market], needs: dict[str, int], site_system: str | None,
                    site: tuple | None, fits, max_distance: int, max_days: int, dock_by_hand: bool):
        """ Use what we saw at the stations ourselves, if it is newer than the search results.
        @param fits: Function that tells if a market has the right type, pad and distance from its star.
        """
        for market_id, visit in self._read_saved().get('visits', {}).items():
            days = (time.time() - visit['time']) / 86400
            if days > max_days:
                continue
            seen = Market(**visit['market'])
            if days * 86400 < RESTOCK_SECS:
                seen.stock = visit.get('left', seen.stock)
            stock = {key: qty for key, qty in seen.stock.items() if key in needs}
            found = markets.get(int(market_id))
            if found:
                if days < found.days:
                    found.stock, found.days, found.old = stock, days, False
                continue
            if site and seen.position:
                seen.distance = math.dist(site, seen.position)
            elif visit['site'] != (site_system or '').upper():
                continue
            if stock and fits(seen) and seen.distance <= max_distance:
                markets[seen.market_id] = replace(seen, stock=stock, days=days, dock_by_hand=dock_by_hand and seen.risky)

    def _write_saved(self, saved: dict):
        try:
            with open(self._saved_file + '.tmp', 'w', encoding='utf-8') as f:
                json.dump(saved, f)
            os.replace(self._saved_file + '.tmp', self._saved_file)
        except OSError as e:
            logger.warning(f"Could not save the market data: {e}")

    def _load_saved(self, system: str, key: str, query: ExportQuery) -> list[dict]:
        """ The last good result of a search, if it is not older than the limit for market data. """
        saved = self._read_saved().get(f"{system.upper()}|{key}")
        if not saved or time.time() - saved['time'] > query.max_days * 24 * 3600:
            return []
        self.saved_from = min(saved['time'], self.saved_from or saved['time'])
        when = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(saved['time']))
        return [{**row, 'updatedAt': row.get('updatedAt') or when} for row in saved['markets']
                if (row.get('distance') or 0) <= query.max_distance]

    def _request(self, source: str, method: str, url: str, system: str, **args):
        """ Ask one of the market services. Raises MarketServiceDown if it does not work, or MarketSearchError if it
        does not know the system. """
        if time.time() < self._down_until.get(source, 0):
            raise MarketServiceDown(f"{source} is down.")
        try:
            resp = getattr(requests, method)(url, timeout=30, headers={'User-Agent': 'EDAPGui'}, **args)
            if resp.status_code in (400, 404):
                raise MarketSearchError(f"The market search does not know '{system}'. "
                                        f"Set 'Search near system' to a nearby populated system.")
            resp.raise_for_status()
            return resp.json()
        except (requests.RequestException, ValueError) as e:
            logger.warning(f"Market search with {source} failed: {e}")
            self._down_until[source] = time.time() + DOWN_SECS  # Do not wait for each commodity
            raise MarketServiceDown(f"{source} is down.") from e

    def find(self, system: str, needs: dict[str, int], pad_size: int, max_distance: int, max_arrival: int,
             max_days: int, dock_by_hand: bool = False, planet_ports: bool = False,
             site_system: str | None = None, primary: str = ARDENT, check_old: bool = False) -> list[Market]:
        """ Orbital stations selling any of the needed commodities.
        @param dock_by_hand: The user docks at the station types that the docking computer may hit.
        @param planet_ports: Include ports on planets.
        @param site_system: Measure the distance of the markets from this system.
        @param primary: The source to ask first.
        @param check_old: Include stations with older market data, marked as old.
        """
        self.saved_from = None
        self.sources_used = set()
        # The position comes last, as it matters less if the service is down
        exports = {key: self._get_exports(
            system, key, ExportQuery(min(qty, 100), max_distance, max(max_days, CHECK_DAYS) if check_old else max_days,
                                     pad_size, planet_ports), primary)
                   for key, qty in needs.items()}
        if not self.sources_used and self.saved_from is None and needs and not any(exports.values()):
            raise MarketServiceDown("The market searches (Ardent and Spansh) are down, and there are no saved results.")
        site = self._get_position(site_system) if site_system else None
        station_types = ORBITAL_STATIONS | (PLANET_PORTS if planet_ports else set())
        markets: dict[int, Market] = {}
        for key, rows in exports.items():
            for row in rows:
                station_type = (row.get('stationType') or '').lower()
                if (station_type not in station_types
                        or (row.get('maxLandingPadSize') or 0) < pad_size
                        or row.get('distanceToArrival') is None
                        or row['distanceToArrival'] > max_arrival):
                    continue
                distance = row.get('distance') or 0  # Rounded, and from the search system
                if site and all(row.get(k) is not None for k in ('systemX', 'systemY', 'systemZ')):
                    distance = math.dist(site, (row['systemX'], row['systemY'], row['systemZ']))
                    position = (row['systemX'], row['systemY'], row['systemZ'])
                else:
                    position = None
                risky = station_type in RISKY_STATIONS
                updated = parse_time(row.get('updatedAt'))
                days = max(0.0, (time.time() - updated) / 86400) if updated else 0.0
                market = markets.setdefault(row['marketId'], Market(
                    row['marketId'], row['stationName'], row['systemName'],
                    distance, row['distanceToArrival'], dock_by_hand=dock_by_hand and risky,
                    on_planet=station_type in PLANET_PORTS, risky=risky, old=check_old and days > max_days,
                    days=days, position=position, pad_size=row['maxLandingPadSize']))
                market.stock[key] = row.get('stock') or 0
        self._add_visits(markets, needs, site_system, site, lambda m: (
            m.pad_size >= pad_size and m.arrival <= max_arrival and (planet_ports or not m.on_planet)),
            max_distance, max_days, dock_by_hand)
        return list(markets.values())


@dataclass
class Progress:
    """ What the assist is doing, for the Colonization tab. Written by the assist, only read by the GUI. """
    running: bool = False
    step: str = ""
    step_since: float = 0.0
    started: float = 0.0
    ended: float = 0.0
    result: str = ""  # Why it ended
    trip: str = ""
    source: str = ""  # Where the market data came from
    hold: str = ""
    site: str = ""
    needs: dict[str, int] = field(default_factory=dict)
    names: dict[str, str] = field(default_factory=dict)  # Commodity key: name shown in game
    percent: float = 0.0
    capacity: int = 0
    deliveries: int = 0
    delivered: int = 0
    first_delivery: tuple[float, int] | None = None  # (time, units)
    last_delivery: float = 0.0
    planet_ports: bool = False  # Construction_PlanetPorts of this run

    def reachable(self) -> dict[str, int]:
        """ The needs that this run can buy: without planetary ports, not the goods made only on planets. """
        return {k: q for k, q in self.needs.items() if self.planet_ports or k not in SURFACE_ONLY}

    def add_delivery(self, units: int):
        self.last_delivery = time.time()
        if self.first_delivery is None:
            self.first_delivery = (self.last_delivery, units)
        self.deliveries += 1
        self.delivered += units

    def secs_left(self) -> float | None:
        """ Time to deliver the rest at the pace of this run, or None before the first delivery. """
        if self.first_delivery is None:
            return None
        # From delivery to delivery is a whole round trip. The first one may have started half way.
        start, units = self.first_delivery
        units, secs = self.delivered - units, self.last_delivery - start
        if units <= 0 or secs <= 0:
            units, secs = self.delivered, self.last_delivery - self.started
        return sum(self.reachable().values()) * secs / units


class ConstructionAssist:
    def __init__(self, ed_ap, cb):
        self.ap = ed_ap
        self._use_mission_list = True
        self.allow_checks = False  # The user has allowed checks of stations with old market data in this run
        self.ap_ckb = cb
        self.finder = MarketFinder()
        self.progress = Progress()
        self.activity = deque(maxlen=300)  # (number, time, text)
        self._activity_count = 0
        self._reset()

    def _reset(self):
        self._site = {}
        self._site_id = 0
        self._depot = {}
        self._bad_markets = set()
        self._failed_checks = 0  # Of stations with old market data
        self._bad_items = set()  # (market id, commodity)
        self._seen_stock = {}  # Market id: (time, stock). Actual stock seen, which replaces the searched stock.

    def _log(self, msg: str):
        self.ap_ckb('log+vce', msg)

    def add_activity(self, text: str):
        """ Keep a message for the activity list in the Colonization tab. """
        self._activity_count += 1
        self.activity.append((self._activity_count, time.strftime('%H:%M:%S'), text))

    def _step(self, text: str):
        self.progress.step = text
        self.progress.step_since = time.time()
        logger.info(f"Construction Assist step: {text}")

    def _name(self, key: str) -> str:
        return self.progress.names.get(key, key)

    def _list(self, goods: dict[str, int]) -> str:
        return ", ".join(f"{qty:,} t {self._name(key)}" for key, qty in goods.items() if qty > 0)

    def _show_site(self):
        self.progress.needs = get_needs(self._depot)
        self.progress.percent = (self._depot.get('ConstructionProgress') or 0) * 100

    def _show_hold(self):
        cargo = self._cargo()
        self.progress.hold = f"{sum(cargo.values()):,} of {self.progress.capacity:,} t"
        if any(cargo.values()):
            self.progress.hold += f" ({self._list(cargo)})"

    def run(self, market_id):
        """ Haul to the construction site until it is complete or something goes wrong. """
        self._reset()
        self._use_mission_list = True
        self.progress = Progress(running=True, started=time.time(), result="Stopped before it was finished.",
                                 planet_ports=bool(self.ap.config.get('Construction_PlanetPorts')))
        try:
            self._step("Checking the site and the ship")
            self._start(market_id)
            self._haul()
            self.progress.result = "The site has everything it needs."
            self._log("Construction Assist: the site has everything it needs.")
        except (AssistStop, MarketSearchError) as e:
            self.progress.result = f"Stopped: {e}"
            logger.warning(f"Construction Assist stopped: {e}")
            self._log(f"Construction Assist stopped. {e}")
        except Exception as e:
            self.progress.result = f"Stopped by an error: {e}"
            raise
        finally:  # Also when the user stops it
            self.progress.ended = time.time()
            self.progress.running = False
        self.ap.update_ap_status("Idle")

    def _start(self, market_id):
        sites = read_construction() or {}
        site = sites.get(str(market_id))
        if site is None:
            raise AssistStop("Construction site not found. Dock at it once to record what it needs.")
        if not isinstance(site.get('StationName'), str) or not site['StationName'] or not site.get('SystemName'):
            raise AssistStop("The site's name is not known. Dock at it once to record it.")
        if 'PLANETARY CONSTRUCTION' in site['StationName'].upper():
            raise AssistStop("Only orbital construction sites are supported.")

        ship = self.ap.jn.ship_state()
        if not ship['cargo_capacity']:
            raise AssistStop("The ship has no cargo capacity.")
        if not ship['has_adv_dock_comp']:
            raise AssistStop("An Advanced Docking Computer is required.")
        if ship['ship_size'] not in PAD_SIZES:
            raise AssistStop("The ship's landing pad size is not known.")
        if self.ap.config['AutomaticLogout']:
            raise AssistStop("Turn off 'Automatic logout', as it would log out after the first route.")

        self._site = site
        self._site_id = int(market_id)
        self._depot = site
        self.progress.capacity = ship['cargo_capacity']
        self.progress.site = f"{display_name(site['StationName'])} in {site['SystemName']}"
        self.progress.names = {commodity_key(i['Name']): i.get('Name_Localised') or commodity_key(i['Name'])
                               for i in site['ResourcesRequired']}
        self._show_site()

    def _haul(self):
        stops = 0
        while True:
            if self._depot.get('ConstructionFailed'):
                raise AssistStop("The construction has failed.")
            needs = get_needs(self._depot)
            if self._depot.get('ConstructionComplete') or not needs:
                return

            self._show_hold()
            cargo = self._cargo()
            capacity = self.ap.jn.ship_state()['cargo_capacity']
            free = capacity - sum(cargo.values())
            useful = sum(min(cargo.get(key, 0), qty) for key, qty in needs.items())
            to_buy = {key: qty - cargo.get(key, 0) for key, qty in needs.items() if qty > cargo.get(key, 0)}

            choice = None
            if to_buy and free > 0 and not (useful and (stops >= MAX_BUY_STOPS or free < capacity * MIN_FREE_FRACTION)):
                choice = self._choose_market(to_buy, free, useful)

            if choice is not None:
                self._buy_at(choice, to_buy, free)
                stops += 1
            elif useful:
                self._deliver()
                stops = 0
            elif free <= 0:
                raise AssistStop("The hold is full of cargo the site does not need.")
            else:
                raise AssistStop(f"No suitable market found for: {', '.join(sorted(to_buy))}.")

    # --- Markets ---

    def find_markets(self, system: str, needs: dict[str, int]) -> list[Market]:
        """ Markets selling the needed commodities, using the configured limits, without the excluded ones. """
        cfg = self.ap.config
        excluded = excluded_stations(cfg.get('Construction_ExcludeStations', ''))
        return [m for m in self._find(system, needs) if m.station.upper() not in excluded]

    def _find(self, system: str, needs: dict[str, int]) -> list[Market]:
        cfg = self.ap.config
        return self.finder.find(cfg['Construction_SearchSystem'] or system, needs,
                                PAD_SIZES.get(self.ap.jn.ship_state()['ship_size'], 3),
                                cfg['Construction_MaxDistance'], cfg['Construction_MaxArrivalLS'],
                                cfg['Construction_MaxDaysAgo'], cfg['Construction_DockByHand'],
                                cfg['Construction_PlanetPorts'], system, cfg['Construction_MarketSource'],
                                check_old=True)

    def source_text(self) -> str:
        """ Where the data of the last search came from: the chosen source, the fallback or saved results. """
        primary = self.ap.config['Construction_MarketSource']
        if self.finder.saved_from:
            when = time.strftime('%Y-%m-%d %H:%M', time.localtime(self.finder.saved_from))
            return f"{' and '.join(MARKET_SOURCES)} do not work. Fallback: saved market data from {when}."
        others = sorted(self.finder.sources_used - {primary})
        if others:
            return f"{primary} does not work. Fallback: market data from {others[0]}."
        return f"Market data from {primary}, as chosen."

    def jump_range(self) -> float:
        """ How far we can jump fully loaded, in ly. """
        return self.ap.jn.ship_state().get('loaded_jump_range') or DEFAULT_JUMP_RANGE

    def rank(self, markets: list[Market], to_buy: dict[str, int], free: int,
             suggest: bool = False) -> list[tuple[Market, dict[str, int]]]:
        """ Useful markets and what to buy there, best first, using the configured options.
        @param suggest: Include stations worth a check, even if we may not fly there on our own.
        """
        avoid = self.ap.config['Construction_AvoidDodec']
        check = suggest or self.checks_old_markets()
        return rank_markets(markets, to_buy, free, self.jump_range(), avoid, check)

    def checks_old_markets(self) -> bool:
        """ May we fly to stations with old market data to check them? """
        return self.allow_checks and self._failed_checks < MAX_FAILED_CHECKS

    def markets_to_check(self, system: str, needs: dict[str, int]) -> list[tuple[Market, dict[str, int]]]:
        """ Stations with old market data that may have goods that we would otherwise have to get from further away, or
        from a Dodec with 'Construction_AvoidDodec'. """
        capacity = self.ap.jn.ship_state()['cargo_capacity'] or 0
        return self._worth_a_check(self.find_markets(system, needs), needs, capacity)

    def _worth_a_check(self, markets: list[Market], needs: dict[str, int],
                       free: int) -> list[tuple[Market, dict[str, int]]]:
        avoid = self.ap.config['Construction_AvoidDodec']
        good = [m for m in markets if not m.old and not (avoid and m.risky) and m.distance <= self.jump_range()]
        # A good station with a small stock does not cover a large need
        missing = {key: qty - sum(m.stock.get(key, 0) for m in good) for key, qty in needs.items()}
        missing = {key: qty for key, qty in missing.items() if qty > 0}
        return [(m, plan) for m, plan in self.rank(markets, missing, free, suggest=True) if m.old]

    def _usable_markets(self, to_buy: dict[str, int]) -> list[Market]:
        """ The markets found, without what failed before and with the stock that we saw ourselves. """
        markets = []
        for m in self.find_markets(self._site['SystemName'], to_buy):
            if m.market_id in self._bad_markets:
                continue
            seen = self._seen_stock.get(m.market_id)
            stock = seen[1] if seen and time.time() - seen[0] < CACHE_SECS else m.stock
            stock = {k: v for k, v in stock.items() if (m.market_id, k) not in self._bad_items}
            markets.append(replace(m, stock=stock))
        return markets

    def _next_check(self) -> Market | None:
        """ The station to check after delivering the cargo, or None. """
        if not self.checks_old_markets():
            return None
        cargo = self._cargo()
        needs = {key: qty - cargo.get(key, 0) for key, qty in get_needs(self._depot).items()
                 if qty > cargo.get(key, 0)}
        if not needs:
            return None
        try:
            checks = self._worth_a_check(self._usable_markets(needs), needs, self.ap.jn.ship_state()['cargo_capacity'])
        except MarketSearchError as e:  # This is only for information, so deliver anyway
            logger.warning(f"Could not look for the next station to check: {e}")
            return None
        return checks[0][0] if checks else None

    def _choose_market(self, to_buy: dict[str, int], free: int, useful: int = 0) -> Market | None:
        """ The market to buy at next, or None if there is none or if the cargo should be delivered first.
        @param useful: Units on board that the site needs.
        """
        self._step(f"Searching markets for {len(to_buy)} commodities")
        self.progress.trip = ""
        self.ap.update_ap_status("Finding market")
        markets = self._usable_markets(to_buy)

        self.progress.source = self.source_text()
        self.ap_ckb('log', self.progress.source)
        checks = self._worth_a_check(markets, to_buy, free) if self.checks_old_markets() else []
        for m in markets:  # Buying where we are saves a trip, even if another market is faster to reach from the site
            if self._docked_at(m.market_id) and allocate(to_buy, m.stock, free):
                self._log(f"Buying at {m.station} first, as we are already here." +
                          (" Then delivering, and then the next check." if checks else ""))
                return m
        ranked = self.rank(markets, to_buy, free)
        if not ranked:
            return None
        if checks:  # The user agreed to these, so they come first, but deliver what we have before
            if useful >= MIN_DELIVERY * self.ap.jn.ship_state()['cargo_capacity']:
                return None
            ranked = checks
        best = ranked[0][0]
        if best.distance > self.jump_range():
            self._log(f"No market within one loaded jump ({self.jump_range():.1f} ly) has what is needed.")
        elif best.risky and self.ap.config['Construction_AvoidDodec']:
            self._log("Only Dodec stations have what is needed within one jump.")
        return best

    def _reject_market(self, market: Market, reason: str):
        self._bad_markets.add(market.market_id)
        self._log(f"Skipping {market.station}: {reason}")
        if market.old:  # It was only a check
            self._failed_checks += 1
            if self._failed_checks >= MAX_FAILED_CHECKS:
                self._log(f"{MAX_FAILED_CHECKS} checks of old markets failed, no more will be tried in this run.")
            return
        if len(self._bad_markets) - self._failed_checks >= MAX_BAD_MARKETS:
            raise AssistStop(f"{MAX_BAD_MARKETS} markets could not be used.")

    def _buy_at(self, market: Market, to_buy: dict[str, int], free: int):
        if market.old:
            self._log(f"Going to {market.station} in {market.system} to check its market. "
                      f"The data is {market.days:.0f} days old.")
        elif not self._docked_at(market.market_id):
            self._log(f"Going to {market.station} in {market.system} to buy commodities.")
        expected = allocate(to_buy, market.stock, free)
        self.progress.trip = (f"Buy at {market.station}, {market.system} ({market.distance:.0f} ly from the site). "
                              f"Expected: {self._list(expected)}")
        if not self._travel(market.system, market.station, market.market_id, dock_by_hand=market.dock_by_hand,
                            on_planet=market.on_planet):
            self._reject_market(market, "could not dock there.")
            return

        self._step("Opening the commodities market")
        stn = self.ap.stn_svcs_in_ship
        parser = stn.commodities_market.market_parser
        if not self._open_market(stn, parser, market.market_id):
            self.ap.ship_control.goto_cockpit_view()
            self._reject_market(market, "could not open the commodities market.")
            return

        # What is really for sale, in the order shown on screen
        items = [(commodity_key(i['Name']), i) for i in parser.get_buyable_items() or []]
        stock = {key: item['Stock'] for key, item in items}
        arrived_with = dict(stock)
        self.finder.record_visit(market, stock, self._site['SystemName'])
        plan = allocate(to_buy, {k: v for k, v in stock.items() if (market.market_id, k) not in self._bad_items}, free)

        if plan and (plan.keys() != expected.keys() or sum(plan.values()) != sum(expected.values())):
            restocked = market.market_id in self._seen_stock and any(
                stock[key] > market.stock.get(key, 0) for key in plan)
            self._log((f"{market.station} has restocked" if restocked else
                       f"The stock at {market.station} is not as expected") + f", buying {self._list(plan)} instead.")

        total = 0
        if plan:
            stn.commodities_market.select_buy(self.ap.keys)
        # Work from the bottom of the list up. An item that sells out leaves the list and moves up the items
        # below it, so this keeps the positions of the remaining items correct.
        for key, item in reversed(items):
            if key not in plan:
                continue
            before = self._cargo()
            space = self.ap.jn.ship_state()['cargo_capacity'] - sum(before.values())
            # A single lost key press spoils the purchase. If nothing arrives, start again from the cockpit.
            for attempt in range(MAX_BUY_TRIES):
                if attempt > 0:
                    self._step("Opening the commodities market again")
                    self._log(f"Nothing was bought, trying again ({attempt + 1} of {MAX_BUY_TRIES}).")
                    if not self._open_market(stn, parser, market.market_id, reopen=True):
                        break
                    if self._cargo() != before:
                        break  # It was bought after all
                    stn.commodities_market.select_buy(self.ap.keys)
                self._step(f"Buying {min(plan[key], space):,} t {item['Name_Localised']} "
                           f"(try {attempt + 1} of {MAX_BUY_TRIES})")
                ordered, _ = stn.commodities_market.buy_commodity(self.ap.keys, item['Name_Localised'], plan[key],
                                                                  space, check=True)
                if ordered:
                    self._step(f"Waiting for the {item['Name_Localised']} to arrive in the hold")
                    if self._wait(lambda: self._cargo() != before, 10):
                        break
                self._save_screen('buy_failed')
            after = self._cargo()
            wrong = [k for k in after if k != key and after[k] > before.get(k, 0)]
            if wrong:
                raise AssistStop(f"Bought {', '.join(wrong)} instead of {key}. Check the commodities market screen.")
            bought = after.get(key, 0) - before.get(key, 0)
            if bought <= 0:
                self._bad_items.add((market.market_id, key))
                self.ap_ckb('log', f"Could not buy {item['Name_Localised']}.")
            else:
                self.ap_ckb('log', f"Bought {bought:,} t {item['Name_Localised']}.")
            self._show_hold()
            total += max(bought, 0)
            stock[key] -= max(bought, 0)
            self.finder.record_visit(market, arrived_with, self._site['SystemName'], stock)

        self._seen_stock[market.market_id] = (time.time(), stock)
        self.ap.ship_control.goto_cockpit_view()
        if total == 0:
            self._reject_market(market, "nothing could be bought.")

    def _save_screen(self, name: str):
        """ Keep a picture of the game, to find out what went wrong. """
        try:
            path = f"{self.ap.debug_image_folder}/{name} {time.strftime('%Y-%m-%d %H-%M-%S')}.png"
            cv2.imwrite(path, self.ap.scr.get_screen_full())
            logger.info(f"Saved screen to {path}")
        except Exception as e:
            logger.warning(f"Could not save the screen: {e}")

    def _open_market(self, stn, parser, market_id: int, reopen: bool = False) -> bool:
        """ Open the commodities market and wait for the game to write its data.
        @param reopen: We had this market open before, so the data we have is fine.
        """
        old = (parser.get_market_data() or {}).get('timestamp')
        if not stn.goto_commodities_market():
            return False

        def updated():
            data = parser.get_market_data()
            return bool(data) and (reopen or data['timestamp'] != old) and data['MarketID'] == market_id
        return self._wait(updated, 30)

    # --- Construction site ---

    def _deliver(self):
        # If we are already docked, the last event is from this visit
        previous = None if self._docked_at(self._site_id) else self._depot_event()
        check = self._next_check()
        site = display_name(self._site['StationName'])
        self._log(f"Delivering to {site} first, then going to check {check.station}." if check
                  else f"Delivering to {site}.")
        self.progress.trip = f"Deliver {self._list(self._cargo())} to {self.progress.site}" + (
            f", then check {check.station} in {check.system}" if check else "")
        if not self._travel(self._site['SystemName'], self._site['StationName'], self._site_id,
                            self.ap.config['Construction_GalBookmarkNumber'], mission=True):
            raise AssistStop("Could not dock at the construction site.")
        if self.ap.jn.ship_state()['exp_station_type'] not in (StationType.SpaceConstructionDepot,
                                                               StationType.ColonisationShip):
            raise AssistStop("The destination is not an orbital construction site.")

        # Others may have delivered since the last visit
        self._step("Waiting for the site to report what it needs")
        if not self._wait(lambda: self._new_depot_event(previous), 60):
            raise AssistStop("The game did not report what the site needs.")
        self._depot = self._depot_event()
        self._show_site()
        needs = get_needs(self._depot)
        before = self._cargo()
        if self._depot['ConstructionComplete'] or not any(before.get(key) for key in needs):
            return

        def carried():
            cargo = self._cargo()
            return sum(cargo.get(key, 0) for key in needs)

        carried_before = carried()
        provided_before = total_provided(self._depot)
        stn = self.ap.stn_svcs_in_ship
        self._step(f"Transferring {carried_before:,} t to the site")
        stn.goto_construction_services()
        stn.sell_to_colonisation_ship(self.ap)
        self._wait(lambda: carried() < carried_before, 10)
        self.ap.ship_control.goto_cockpit_view()

        delivered = carried_before - carried()
        if delivered <= 0:
            raise AssistStop("The delivery did not go through. The cargo is still on board.")

        self._step("Waiting for the site to confirm the delivery")
        # Wait for the site to report the delivery, or we would buy the same goods again
        def reported():
            depot = self._depot_event()
            return depot is not None and total_provided(depot) >= provided_before + delivered
        if not self._wait(reported, 60):
            raise AssistStop(f"Delivered {delivered} units, but the site did not report them.")
        self._depot = self._depot_event()
        self.progress.add_delivery(delivered)
        self._show_site()
        self._show_hold()
        self._log(f"Delivered {delivered} units. "
                  f"Construction is {self._depot['ConstructionProgress'] * 100:.0f}% complete.")

    def _depot_event(self) -> dict | None:
        """ The latest construction depot journal event, if it is for our site. """
        depot = self.ap.jn.ship_state()['ConstructionDepotDetails']
        if isinstance(depot, dict) and depot.get('MarketID') == self._site_id:
            return depot
        return None

    def _new_depot_event(self, previous: dict | None) -> bool:
        # The journal parser makes a new dict for each event, even if the contents are the same
        depot = self._depot_event()
        return depot is not None and depot is not previous

    # --- Travel ---

    def _docked_at(self, market_id: int) -> bool:
        return self.ap.status.get_flag(FlagsDocked) and self.ap.jn.ship_state()['MarketID'] == market_id

    def _travel(self, system: str, station: str, market_id: int, gal_bookmark: int = 0,
                mission: bool = False, dock_by_hand: bool = False, on_planet: bool = False) -> bool:
        """ Travel to and dock at a station. The market ID confirms that it is the right one.
        @param mission: The station is the target of a mission, so the route can be plotted from the mission list.
        @param dock_by_hand: Stop after dropping at the station and wait for the user to dock.
        @param on_planet: The station is a port on a planet.
        """
        ap = self.ap
        station = display_name(station)
        for _ in range(MAX_TRAVEL_TRIES):
            if self._docked_at(market_id):
                return True

            if ap.jn.ship_state()['cur_star_system'].upper() != system.upper():
                self._step(f"Flying to the {system} system")
                self._log(f"Targeting system {system}.")
                if ap.status.get_flag(FlagsDocked):
                    # Plot the route while the docking computer flies us out, instead of before
                    plotted = []
                    ap.waypoint_undock_seq(while_launching=lambda: plotted.append(self._plot_route(system, mission)))
                    if plotted != [True]:
                        ap.ship_control.goto_cockpit_view()
                        continue  # Plot it again, now in space
                elif not self._plot_route(system, mission):
                    ap.ship_control.goto_cockpit_view()
                    continue
                ap.arrival_station = '' if on_planet else station
                try:
                    jumped = ap.jump_to_system(ap.scrReg)
                finally:
                    ap.arrival_station = ''
                if not jumped:
                    raise AssistStop(f"Could not jump to {system}.")
                if ap.jn.ship_state()['cur_star_system'].upper() != system.upper():
                    continue

            self._step(f"Selecting {station} as the target")
            self._log(f"Targeting station {station}.")
            if gal_bookmark > 0:
                targeted = ap.galaxy_map.set_gal_map_dest_bookmark(
                    ap, ap.config['Construction_GalBookmarkType'], gal_bookmark)
            else:
                current = (ap.status.get_cleaned_data() or {}).get('Destination_Name') or ''
                # The status file keeps the name after the target is unlocked, but then there is no compass
                logger.debug(f"Target on arrival: '{current}'")
                # The ship's Supercruise Assist does not land on planets
                targeted = ((not on_planet and ap.target_with_supercruise_assist(station))
                            or (display_name(current).upper() == station.upper() and ap.have_destination(ap.scrReg))
                            or ap.nav_panel.lock_destination(station))
            if not targeted:
                ap.ship_control.goto_cockpit_view()
                if getattr(ap.nav_panel, 'not_in_list', False):
                    # The game does not list stations on bodies that have not been scanned yet
                    self._log(f"{station} is not in the navigation panel. If its body shows as 'Unexplored', "
                              f"scanning the system with the FSS will add it.")
                    return False
                continue

            self._step(f"Flying to {station}" + ("" if dock_by_hand else " and docking"))
            if on_planet:
                try:
                    PlanetLanding(ap).land(station)
                except PlanetLandingError as e:
                    # Do not try again on our own so close to a planet
                    raise AssistStop(f"{e} Please take over.") from e
                sleep(1)  # Allow the status file to update
                continue
            try:
                ap.supercruise_to_station(ap.scrReg, station, do_docking=not dock_by_hand)
            finally:
                ap.sca_requested_for = ''
            sleep(1)  # Allow the status file to update
            if dock_by_hand and self._dropped_at(station):
                self._wait_for_user_to_dock(station, market_id)

        return self._docked_at(market_id)

    def _plot_route(self, system: str, mission: bool) -> bool:
        """ Plot the route to a system in the galaxy map and target its first jump. """
        ap = self.ap
        plotted = False
        if mission and self._use_mission_list:
            plotted = ap.galaxy_map.set_gal_map_destination_mission(ap, system)
            self._use_mission_list = plotted  # Do not lose time with it again if it does not work
            self._log("Route plotted from the mission list." if plotted
                      else "Could not use the mission list, entering the system name instead.")
        if not plotted and not ap.galaxy_map.set_gal_map_destination_text(ap, system, ap.jn.ship_state):
            return False
        ap.keys.send('TargetNextRouteSystem')
        return True

    def _dropped_at(self, station: str) -> bool:
        """ Have we dropped from supercruise at the station, and not somewhere else? """
        # The journal may be a few seconds late
        return self._wait(lambda: display_name(
            self.ap.jn.ship_state().get('SupercruiseDestinationDrop_type') or '').upper() == station.upper(), 10)

    def _wait_for_user_to_dock(self, station: str, market_id: int):
        self._step(f"Waiting for you to dock at {station} by hand")
        self.ap.ap_ckb('log+vce', "Please dock by hand. The docking computer may hit this station.")
        if not self._wait(lambda: self._docked_at(market_id), DOCK_BY_HAND_SECS):
            raise AssistStop(f"You did not dock at {station} within {DOCK_BY_HAND_SECS // 60} minutes.")
        self._log("Docked by hand, continuing. Please do not touch the controls.")
        sleep(3)  # Wait for the station screen
        self.ap.refuel_repair_rearm()

    # --- Helpers ---

    def _cargo(self) -> dict[str, int]:
        """ Units in the hold by commodity, including limpets. """
        parser = self.ap.waypoint.cargo_parser
        parser.get_cargo_data()
        counts = {}
        for item in parser.get_items():
            key = commodity_key(item['Name'])
            counts[key] = counts.get(key, 0) + item['Count']
        return counts

    @staticmethod
    def _wait(condition, timeout: float) -> bool:
        for _ in range(int(timeout * 2)):
            if condition():
                return True
            sleep(0.5)
        return condition()
