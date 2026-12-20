import copy
import unittest
from types import SimpleNamespace
from unittest import mock

import ConstructionAssist as ca
from ConstructionAssist import ConstructionAssist, Market, MarketSearchError
from EDJournal import StationType

""" Tests the Construction Assist logic against a simulated game. Elite Dangerous is not required. """

SITE = 99


class FakeGame:
    """ Stands in for both the autopilot and the game. """
    def __init__(self, needs, markets, capacity=100):
        self.markets = {m.market_id: m for m in markets}
        self.real_stock = {m.market_id: dict(m.stock) for m in markets}
        self.hold = {}
        self.trips = []
        self.logs = []
        self.buy_works = self.deliver_works = self.dock_works = self.jump_works = True
        self.buys_wrong_item = False
        self.lost_buys = 0  # Number of purchases that fail before one works
        self.buy_tries = 0
        self.others_deliver = 0
        self.target = None
        self.docked = False
        self.depot = {'MarketID': SITE, 'SystemName': 'Home', 'StationName': 'Orbital Construction Site: Test',
                      'ConstructionProgress': 0.0, 'ConstructionComplete': False, 'ConstructionFailed': False,
                      'ResourcesRequired': [{'Name': f'${k}_name;', 'Name_Localised': k.title(),
                                             'RequiredAmount': v, 'ProvidedAmount': 0} for k, v in needs.items()]}
        self.ship = {'cargo_capacity': capacity, 'has_adv_dock_comp': True, 'ship_size': 'L', 'MarketID': 0,
                     'cur_star_system': 'Elsewhere', 'exp_station_type': StationType.Unknown,
                     'ConstructionDepotDetails': dict[str, any]}
        self.config = {**ca.CONSTRUCTION_CONFIG, 'AutomaticLogout': False}

        self.scrReg = None
        self.keys = SimpleNamespace(send=lambda *a, **k: None)
        self.jn = SimpleNamespace(ship_state=lambda: self.ship)
        self.destination = {}
        self.status = SimpleNamespace(get_flag=lambda flag: self.docked, get_cleaned_data=lambda: self.destination)
        self.ship_control = SimpleNamespace(goto_cockpit_view=lambda: True)
        self.galaxy_map = SimpleNamespace(
            set_gal_map_destination_text=self.target_system, set_gal_map_destination_mission=self.target_mission)
        self.auto_docks, self.user_docks, self.drops_at_station = [], True, True
        self.services_used = 0
        self.mission_works, self.mission_tries = True, 0
        self.nav_panel = SimpleNamespace(lock_destination=self.target_station)
        self.target_with_supercruise_assist = lambda station: False
        self.waypoint = SimpleNamespace(cargo_parser=SimpleNamespace(
            get_cargo_data=lambda: None,
            get_items=lambda: [{'Name': k, 'Count': v} for k, v in self.hold.items() if v]))
        self.market_time = 0
        self.market_data = None
        self.stn_svcs_in_ship = SimpleNamespace(
            goto_commodities_market=self.open_market, goto_construction_services=lambda: True,
            sell_to_colonisation_ship=self.deliver,
            commodities_market=SimpleNamespace(
                select_buy=lambda keys: True, buy_commodity=self.buy,
                market_parser=SimpleNamespace(get_market_data=lambda: self.market_data,
                                              get_buyable_items=self.buyable)))

    def update_ap_status(self, txt):
        pass

    def ap_ckb(self, msg, body=None):
        self.logs.append(body)

    def refuel_repair_rearm(self):
        self.services_used += 1

    def target_system(self, ap, system, cb):
        self.target = system
        return True

    def target_mission(self, ap, system):
        self.mission_tries += 1
        if self.mission_works:
            self.target = system
        return self.mission_works

    def jump_to_system(self, scr):
        if self.jump_works:
            self.docked = False
            self.ship['cur_star_system'] = self.target
        return self.jump_works

    def target_station(self, station):
        self.target = station
        return True

    def supercruise_to_station(self, scr, station, do_docking=True):
        self.auto_docks.append(do_docking)
        self.ship['SupercruiseDestinationDrop_type'] = station if self.drops_at_station else 'Elsewhere'
        self.docked = self.dock_works and (do_docking or (self.user_docks and self.drops_at_station))
        if not self.docked:
            return
        ids = [m.market_id for m in self.markets.values() if m.station == station]
        self.ship['MarketID'] = ids[0] if ids else SITE
        self.trips.append(self.ship['MarketID'])
        self.ship['exp_station_type'] = StationType.Starport if ids else StationType.SpaceConstructionDepot
        if not ids:
            item = self.depot['ResourcesRequired'][0]
            item['ProvidedAmount'] = min(item['RequiredAmount'], item['ProvidedAmount'] + self.others_deliver)
            self.depot_event()

    def depot_event(self):
        self.ship['ConstructionDepotDetails'] = copy.deepcopy(self.depot)

    def open_market(self):
        self.market_time += 1
        self.market_data = {'timestamp': self.market_time, 'MarketID': self.ship['MarketID']}
        return True

    def buyable(self):
        # Sold out items leave the list, as in the game
        stock = self.real_stock[self.ship['MarketID']]
        return [{'Name': f'${k}_name;', 'Name_Localised': k.title(), 'Stock': v}
                for k, v in sorted(stock.items()) if v > 0]

    def buy(self, keys, name, qty, free, check=False):
        self.buy_tries += 1
        if not self.buy_works or self.buy_tries <= self.lost_buys:
            return True, qty
        key = 'wrong' if self.buys_wrong_item else name.lower()
        stock = self.real_stock[self.ship['MarketID']]
        qty = min(qty, free, stock.get(name.lower(), 0))
        self.hold[key] = self.hold.get(key, 0) + qty
        stock[name.lower()] -= qty
        return True, qty

    def deliver(self, ap):
        if not self.deliver_works:
            return
        for item in self.depot['ResourcesRequired']:
            key = ca.commodity_key(item['Name'])
            qty = min(self.hold.get(key, 0), item['RequiredAmount'] - item['ProvidedAmount'])
            item['ProvidedAmount'] += qty
            self.hold[key] = self.hold.get(key, 0) - qty
        self.depot_event()

    def run(self):
        assist = ConstructionAssist(self, lambda msg, body=None: self.logs.append(body))
        assist.finder.find = lambda *a: [copy.deepcopy(m) for m in self.markets.values()]
        with mock.patch.object(ca, 'sleep'), \
                mock.patch.object(ca, 'read_construction', lambda: {str(SITE): copy.deepcopy(self.depot)}):
            assist.run(SITE)
        return self.logs[-1]


def market(market_id, distance=10, **stock):
    return Market(market_id, f'Station {market_id}', f'System {market_id}', distance, 100, stock)


class HaulTest(unittest.TestCase):
    def assertComplete(self, game):
        self.assertIn('everything it needs', game.run())
        self.assertEqual(ca.get_needs(game.depot), {})

    def test_hauls_until_complete(self):
        game = FakeGame({'steel': 250}, [market(1, steel=10000)])
        self.assertComplete(game)
        self.assertEqual(game.trips, [1, SITE] * 3)
        self.assertEqual(sum(game.hold.values()), 0)

    def test_items_that_sell_out(self):
        self.assertComplete(FakeGame({'aluminium': 30, 'steel': 30, 'water': 30},
                                     [market(1, aluminium=30, steel=30, water=30)]))

    def test_fills_hold_at_second_market(self):
        game = FakeGame({'steel': 50, 'water': 50}, [market(1, steel=99), market(2, water=99)])
        self.assertComplete(game)
        self.assertEqual(game.trips[-1], SITE)
        self.assertEqual(len(game.trips), 3)

    def test_delivers_cargo_already_on_board(self):
        game = FakeGame({'steel': 90}, [])
        game.hold = {'steel': 90}
        self.assertComplete(game)

    def test_other_commanders_deliver(self):
        game = FakeGame({'steel': 300}, [market(1, steel=10000)])
        game.others_deliver = 100
        self.assertComplete(game)
        self.assertEqual(game.trips, [1, SITE] * 2)

    def test_wrong_stock_in_search(self):
        game = FakeGame({'steel': 100}, [market(1, 5, steel=10000), market(2, 80, steel=10000)])
        game.real_stock[1] = {'steel': 0}
        self.assertComplete(game)
        self.assertEqual(game.trips, [1, 2, SITE])

    def test_stops(self):
        cases = [('deliver_works', False, 'did not go through'), ('jump_works', False, 'Could not jump'),
                 ('buy_works', False, 'No suitable market'), ('dock_works', False, 'No suitable market'),
                 ('buys_wrong_item', True, 'instead of steel')]
        for name, value, reason in cases:
            with self.subTest(name):
                game = FakeGame({'steel': 100}, [market(1, steel=1000)])
                setattr(game, name, value)
                self.assertIn(reason, game.run())

    def test_retries_a_lost_purchase(self):
        game = FakeGame({'steel': 100}, [market(1, steel=1000)])
        game.lost_buys = 2
        self.assertComplete(game)
        self.assertEqual(game.trips, [1, SITE])
        self.assertEqual(game.buy_tries, 3)

    def test_gives_up_on_purchase(self):
        game = FakeGame({'steel': 100}, [market(1, steel=1000), market(2, 80, steel=1000)])
        game.lost_buys = 3
        self.assertComplete(game)
        self.assertEqual(game.trips, [1, 2, SITE])

    def test_does_not_buy_twice_when_cargo_arrives_late(self):
        game = FakeGame({'steel': 300}, [market(1, steel=1000)], capacity=200)
        game.lost_buys = 1
        real_open = game.open_market
        late = [200]

        def open_market():
            if game.buy_tries == 1 and late:
                game.hold['steel'] = late.pop()  # The first purchase arrives while the market opens again
            return real_open()
        game.stn_svcs_in_ship.goto_commodities_market = open_market
        self.assertComplete(game)
        self.assertEqual(game.trips, [1, SITE] * 2)
        self.assertEqual(game.buy_tries, 2)  # The late one, then the second trip

    def test_user_docks_by_hand(self):
        m = market(1, water=500)
        m.dock_by_hand = True
        game = FakeGame({'water': 100}, [m])
        game.run()
        self.assertEqual(ca.get_needs(game.depot), {})
        self.assertEqual((game.auto_docks, game.services_used), ([False, True], 1))  # Docks at the site itself

        game = FakeGame({'water': 100}, [m])
        game.user_docks = False
        self.assertIn('did not dock', game.run())

        game = FakeGame({'water': 100}, [m])
        game.drops_at_station = False  # Pulled out of supercruise on the way
        game.run()
        self.assertNotIn('did not dock', str(game.logs))
        self.assertEqual(game.hold, {})

    def test_planet_port(self):
        m = market(1, water=500)
        m.on_planet = True
        for error in (None, ca.PlanetLandingError('Too steep.')):
            game = FakeGame({'water': 100}, [m])

            def land(assist, station):
                if error:
                    raise error
                game.supercruise_to_station(None, station)
                game.auto_docks.pop()
            with mock.patch.object(ca.PlanetLanding, 'land', land):
                result = game.run()
            if error:
                self.assertIn('Too steep. Please take over.', result)
                self.assertEqual(game.auto_docks, [])
            else:
                self.assertEqual(ca.get_needs(game.depot), {})
                self.assertEqual(game.auto_docks, [True])  # Only at the site

    def test_stops_after_bad_markets(self):
        game = FakeGame({'steel': 100}, [market(i, steel=1000) for i in range(1, 6)])
        game.buy_works = False
        self.assertIn('3 markets could not be used', game.run())
        self.assertEqual(len(game.trips), 3)

    def test_stops_when_hold_is_full_of_other_cargo(self):
        game = FakeGame({'steel': 100}, [market(1, steel=1000)])
        game.hold = {'gold': 100}
        self.assertIn('hold is full', game.run())

    def test_refuses_to_start(self):
        game = FakeGame({'steel': 100}, [])
        game.config['AutomaticLogout'] = True
        self.assertIn('Automatic logout', game.run())
        game = FakeGame({'steel': 100}, [])
        game.depot['StationName'] = 'Planetary Construction Site: Test'
        self.assertIn('Only orbital', game.run())


class PlanTest(unittest.TestCase):
    def test_commodity_key(self):
        self.assertEqual(ca.commodity_key('$CMMComposite_name;'), 'cmmcomposite')
        self.assertEqual(ca.commodity_key('cmmcomposite'), 'cmmcomposite')

    def test_allocate(self):
        self.assertEqual(ca.allocate({'a': 80, 'b': 50, 'c': 5}, {'a': 60, 'b': 500}, 100), {'a': 60, 'b': 40})

    def test_rank_prefers_full_hold_then_distance(self):
        ranked = ca.rank_markets([market(1, 5, a=10), market(2, 40, a=100), market(3, 10, a=100)], {'a': 100}, 100)
        self.assertEqual([m.market_id for m, _ in ranked], [3, 2, 1])

    def test_search_filters(self):
        good = {'marketId': 1, 'stationName': 'A', 'systemName': 'S', 'stationType': 'Coriolis', 'stock': 5,
                'maxLandingPadSize': 3, 'distanceToArrival': 10, 'distance': 1}
        rows = [good, {**good, 'marketId': 2, 'stationType': 'CraterPort'}, {**good, 'marketId': 3, 'stationType': None},
                {**good, 'marketId': 4, 'maxLandingPadSize': 2}, {**good, 'marketId': 5, 'distanceToArrival': 9999}]
        resp = SimpleNamespace(status_code=200, json=lambda: rows, raise_for_status=lambda: None)
        with mock.patch.object(ca.requests, 'get', return_value=resp) as get:
            finder = ca.MarketFinder()
            for _ in range(2):
                found = finder.find('Sol', {'steel': 50}, 3, 50, 2000, 7)
            self.assertEqual([m.market_id for m in found], [1])
            self.assertEqual(get.call_count, 2)  # The system and nearby, then cached

    def test_user_docks_at_dodec_only_if_chosen(self):
        row = {'marketId': 9, 'stationName': 'Fortress', 'systemName': 'A', 'stationType': 'Dodec', 'distance': 5,
               'maxLandingPadSize': 3, 'distanceToArrival': 10, 'stock': 500}
        finder = ca.MarketFinder()
        with mock.patch.object(finder, '_get_exports', return_value=[row]):
            self.assertFalse(finder.find('Sol', {'steel': 50}, 3, 50, 2000, 7)[0].dock_by_hand)
            self.assertTrue(finder.find('Sol', {'steel': 50}, 3, 50, 2000, 7, True)[0].dock_by_hand)
            row['stationType'] = 'Coriolis'
            self.assertFalse(finder.find('Sol', {'steel': 50}, 3, 50, 2000, 7, True)[0].dock_by_hand)
        self.assertFalse(ca.CONSTRUCTION_CONFIG['Construction_DockByHand'])

    def test_planet_ports_only_if_chosen(self):
        row = {'marketId': 9, 'stationName': 'Base', 'systemName': 'A', 'stationType': 'CraterPort', 'distance': 5,
               'maxLandingPadSize': 3, 'distanceToArrival': 10, 'stock': 500}
        finder = ca.MarketFinder()
        with mock.patch.object(finder, '_get_exports', return_value=[row]):
            self.assertEqual(finder.find('Sol', {'steel': 50}, 3, 50, 2000, 7), [])
            self.assertTrue(finder.find('Sol', {'steel': 50}, 3, 50, 2000, 7, planet_ports=True)[0].on_planet)
        self.assertFalse(ca.CONSTRUCTION_CONFIG['Construction_PlanetPorts'])

    def test_unknown_system(self):
        with mock.patch.object(ca.requests, 'get', return_value=SimpleNamespace(status_code=404)):
            with self.assertRaisesRegex(MarketSearchError, 'does not know'):
                ca.MarketFinder().find('Nowhere', {'steel': 50}, 3, 50, 2000, 7)


class TestTimeLeft(unittest.TestCase):
    def test_time_left(self):
        p = ca.Progress(started=1000, needs={'steel': 3000, 'water': 1000})
        self.assertIsNone(p.secs_left())
        with mock.patch.object(ca.time, 'time', return_value=1500):
            p.add_delivery(1000)  # Started half way through a trip
        self.assertEqual(p.secs_left(), 2000)
        with mock.patch.object(ca.time, 'time', return_value=2500):
            p.add_delivery(1000)
        self.assertEqual(p.secs_left(), 4000)
        self.assertEqual((p.deliveries, p.delivered), (2, 2000))


class TestDisplayName(unittest.TestCase):
    def test_colonisation_ship(self):
        self.assertEqual(ca.display_name("$EXT_PANEL_ColonisationShip; England's Pride"),
                         "System Colonisation Ship England's Pride")

    def test_other_station(self):
        self.assertEqual(ca.display_name("Tarter Dock"), "Tarter Dock")

    def _travel(self, compass, module=False):
        name = "$EXT_PANEL_ColonisationShip; England's Pride"
        docked, searched = [], []
        ap = SimpleNamespace(
            jn=SimpleNamespace(ship_state=lambda: {'cur_star_system': 'Sol', 'MarketID': 5}),
            status=SimpleNamespace(get_flag=lambda flag: bool(docked),
                                   get_cleaned_data=lambda: {'Destination_Name': name}),
            nav_panel=SimpleNamespace(lock_destination=lambda station: searched.append(station) or True),
            have_destination=lambda reg: compass,
            target_with_supercruise_assist=lambda station: module,
            supercruise_to_station=lambda reg, station, do_docking: docked.append(station), scrReg=None)
        with mock.patch.object(ca, 'sleep'):
            self.assertTrue(ConstructionAssist(ap, lambda *args: None)._travel('Sol', name, 5))
        return searched

    def test_already_targeted(self):
        self.assertEqual(self._travel(compass=True), [])

    def test_target_was_unlocked(self):
        self.assertEqual(self._travel(compass=False), ["System Colonisation Ship England's Pride"])

    def test_supercruise_assist_locks_the_target(self):
        self.assertEqual(self._travel(compass=False, module=True), [])


if __name__ == '__main__':
    unittest.main()
