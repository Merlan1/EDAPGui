import copy
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

import ConstructionAssist as ca
from ConstructionAssist import ConstructionAssist, Market, MarketSearchError
from EDJournal import StationType, get_loaded_jump_range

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
        self.visits = []
        self.allow_checks = False
        self.left = []
        self.buy_works = self.deliver_works = self.dock_works = self.jump_works = True
        self.buys_wrong_item = False
        self.lost_buys = 0  # Number of purchases that fail before one works
        self.buy_tries = 0
        self.others_deliver = 0
        self.target = None
        self.docked = False
        self.launching = self.plot_fails_launching = False
        self.plots = []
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
        self.plots.append('docked' if self.docked else ('launching' if self.launching else 'in space'))
        if self.launching and self.plot_fails_launching:
            return False
        self.target = system
        return True

    def waypoint_undock_seq(self, while_launching=None):
        self.docked = False
        if while_launching:
            self.launching = True
            while_launching()
            self.launching = False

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
        assist.allow_checks = self.allow_checks

        def record_visit(m, stock, site, left=None):
            self.left.append(left)
            self.visits.append((m.market_id, dict(stock)))
            self.markets[m.market_id].old = False
            self.markets[m.market_id].stock = dict(stock)
        assist.finder.record_visit = record_visit
        assist.finder.find = lambda *a, **k: [copy.deepcopy(m) for m in self.markets.values()]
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

    def test_plots_the_route_while_launching(self):
        game = FakeGame({'steel': 300}, [market(1, steel=1000)])
        self.assertComplete(game)
        self.assertNotIn('docked', game.plots)
        self.assertIn('launching', game.plots)

    def test_plots_again_in_space_if_it_fails_while_launching(self):
        game = FakeGame({'steel': 300}, [market(1, steel=1000)])
        game.plot_fails_launching = True
        self.assertComplete(game)
        self.assertIn('in space', game.plots)

    def test_excluded_station(self):
        game = FakeGame({'steel': 100}, [market(1, distance=5, steel=1000), market(2, distance=15, steel=1000)])
        game.config['Construction_ExcludeStations'] = ' station 1 , Other Station'
        self.assertComplete(game)
        self.assertEqual({m for m, _ in game.visits}, {2})
        self.assertEqual(ca.excluded_stations(''), set())

    def test_avoids_dodec_within_one_jump(self):
        for avoid, distance, first in ((True, 15, 2), (True, 40, 1), (False, 15, 1)):
            dodec, other = market(1, 10, steel=1000), market(2, distance, steel=1000)
            dodec.risky = True
            game = FakeGame({'steel': 100}, [dodec, other])
            game.ship['loaded_jump_range'] = 23.7
            game.config['Construction_AvoidDodec'] = avoid
            self.assertComplete(game)
            self.assertEqual(game.trips, [first, SITE])

    def check_game(self, real, auto=True, count=1):
        """ A Dodec and stations with old data. """
        dodec, old = market(1, 10, steel=1000), [market(i, 15, steel=1000) for i in range(2, 2 + count)]
        dodec.risky = True
        for m in old:
            m.old, m.days = True, 121
        game = FakeGame({'steel': 200}, [dodec] + old)
        for m in old:
            game.real_stock[m.market_id] = dict(real)
        game.config['Construction_AvoidDodec'] = True
        game.allow_checks = auto
        return game

    def test_checks_old_market(self):
        game = self.check_game({'steel': 1000})
        self.assertComplete(game)
        self.assertEqual(game.trips, [2, SITE] * 2)
        self.assertIn((2, {'steel': 1000}), game.visits)
        self.assertIn('121 days old', str(game.logs))

    def test_checks_without_avoiding_dodecs(self):
        # The only station with new data is two jumps away: check the old one first
        game = self.check_game({'steel': 1000})
        game.config['Construction_AvoidDodec'] = False
        game.markets[1].risky, game.markets[1].distance = False, 40
        self.assertComplete(game)
        self.assertEqual(game.trips, [2, SITE] * 2)
        # A Dodec with new data within one jump has it all, and Dodecs are fine: no check
        game = self.check_game({'steel': 1000})
        game.config['Construction_AvoidDodec'] = False
        self.assertComplete(game)
        self.assertNotIn(2, game.trips)

    def test_agreed_check_is_the_first_trip(self):
        for auto, trips in ((True, [2, SITE, 9, SITE]), (False, [9, SITE, 1, SITE])):
            game = self.check_game({'steel': 1000}, auto=auto)
            game.depot['ResourcesRequired'] = [
                {'Name': f'${k}_name;', 'RequiredAmount': 100, 'ProvidedAmount': 0} for k in ('steel', 'water')]
            good = market(9, 5, water=1000)
            game.markets[9], game.real_stock[9] = good, dict(good.stock)
            self.assertComplete(game)
            self.assertEqual(game.trips, trips)

    def test_small_stock_does_not_prevent_a_check(self):
        game = self.check_game({'steel': 1000}, count=2)
        game.depot['ResourcesRequired'][0]['RequiredAmount'] = 1000
        game.real_stock[2] = {'steel': 150}  # The first check finds a station with little stock
        self.assertComplete(game)
        self.assertEqual(game.trips[:4], [2, SITE, 3, SITE])
        told = [x for x in game.logs if x and x.startswith('Delivering')]
        self.assertIn('first, then going to check Station 3', told[0])
        self.assertNotIn('check', str(told[1:]))  # Nothing left to check
        self.assertNotIn(1, game.trips)

    def test_buys_here_and_delivers_before_a_check(self):
        def start(here, **stock):
            """ Docked at a station, with a check waiting. """
            game = self.check_game({'steel': 1000})
            needs = {'steel': 200, 'water': 50}
            game.depot['ResourcesRequired'] = [
                {'Name': f'${k}_name;', 'RequiredAmount': v, 'ProvidedAmount': 0} for k, v in needs.items()]
            if here != 1:
                game.markets[here], game.real_stock[here] = market(here, 5, **stock), dict(stock)
            game.docked = True
            game.ship.update(MarketID=here, cur_star_system=f'System {here}')
            return game

        game = start(9, water=50)  # Half a load
        self.assertComplete(game)
        self.assertEqual(game.trips, [SITE] + [2, SITE] * 2)
        game = start(1)  # The Dodec. We are docked already, so nothing can be hit on the way in.
        game.markets[8], game.real_stock[8] = market(8, 5, water=50), {'water': 50}
        self.assertComplete(game)
        self.assertEqual(game.trips[:2], [SITE, 2])
        game = start(9, water=5)  # Too little for a trip
        self.assertEqual(game.run() and game.trips[:2], [2, SITE])
        game = start(9, gold=50)  # Nothing the site needs
        self.assertEqual(game.run() and game.trips[:2], [2, SITE])
        game = start(9, gold=50)  # Cargo from before
        game.hold = {'steel': 100}  # A full hold
        self.assertEqual(game.run() and game.trips[:2], [SITE, 2])
        self.assertIn('first, then going to check Station 2', str(game.logs))
        with mock.patch.object(ConstructionAssist, '_usable_markets', side_effect=ca.MarketSearchError('down')):
            game = start(9, gold=50)
            game.hold = {'steel': 100}
            self.assertEqual(game.run() and game.trips, [SITE])  # Delivers even if the search fails

    def test_buys_where_it_is_docked(self):
        def start(here, **stock):
            game = FakeGame({'steel': 200}, [market(1, 5, steel=1000), market(2, 20, **stock)])  # 1 is closer
            game.docked = here is not None
            game.ship.update(MarketID=here or 0, cur_star_system=f'System {here}')
            return game
        game = start(2, steel=1000)
        self.assertComplete(game)
        self.assertEqual(game.trips, [SITE, 1, SITE])
        self.assertIn('already here', str(game.logs))
        for game in (start(2, gold=1000), start(None, steel=1000)):  # Nothing useful here, or not docked
            self.assertComplete(game)
            self.assertEqual(game.trips, [1, SITE] * 2)

    def test_tells_if_it_buys_something_else(self):
        def run(restock, real=None):
            game = FakeGame({'aluminium': 200, 'steel': 60, 'titanium': 60},
                            [market(1, aluminium=130, steel=60, titanium=60)])
            if real:
                game.real_stock[1] = real
            deliver, trips = game.stn_svcs_in_ship.sell_to_colonisation_ship, []

            def delivered(ap):
                deliver(ap)
                if restock:
                    game.real_stock[1]['aluminium'] = 130
            game.stn_svcs_in_ship.sell_to_colonisation_ship = delivered
            buy_at = ConstructionAssist._buy_at

            def spy(assist, *args):
                buy_at(assist, *args)
                trips.append(assist.progress.trip)
            with mock.patch.object(ConstructionAssist, '_buy_at', spy):
                game.run()
            return [x for x in game.logs if x and x.endswith('instead.')], trips
        told, trips = run(True)
        self.assertEqual(told[0], 'Station 1 has restocked, buying 100 t Aluminium instead.')
        self.assertEqual(trips[0], 'Buy at Station 1, System 1 (10 ly from the site). Expected: 100 t Aluminium')
        self.assertTrue(trips[1].endswith('Expected: 60 t Steel, 40 t Titanium'), trips[1])
        told, _ = run(False, {'steel': 60, 'titanium': 60})
        self.assertEqual(told[0], 'The stock at Station 1 is not as expected, buying 60 t Steel, 40 t Titanium instead.')
        game = FakeGame({'steel': 250}, [market(1, steel=10000)])  # As expected
        self.assertComplete(game)
        self.assertNotIn('instead', str(game.logs))

    def test_failed_checks_do_not_stop_the_run(self):
        game = self.check_game({'water': 5}, count=7)
        self.assertComplete(game)
        self.assertEqual(game.trips, [2, 3, 4, 5, 6, 1, SITE, 1, SITE])  # Five checks, then the Dodec

    def test_no_checks_without_permission(self):
        game = self.check_game({'steel': 1000}, auto=False)
        self.assertComplete(game)
        self.assertEqual(game.trips, [1, SITE] * 2)
        game = self.check_game({'steel': 1000})
        game.config['Construction_AvoidDodec'] = False
        self.assertComplete(game)
        self.assertEqual(game.trips, [1, SITE] * 2)

    def test_asks_only_if_a_check_may_help(self):
        game = self.check_game({})
        assist = ConstructionAssist(game, lambda *a: None)
        markets = list(game.markets.values())
        assist.finder.find = lambda *a, **k: markets
        self.assertEqual([m.market_id for m, _ in assist.markets_to_check('Home', {'steel': 200})], [2])
        markets.append(market(9, 12, steel=1000))  # A good station that is not a Dodec
        self.assertEqual(assist.markets_to_check('Home', {'steel': 200}), [])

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
        ranked = ca.rank_markets([market(1, 5, a=10), market(2, 18, a=100), market(3, 10, a=100)], {'a': 100}, 100)
        self.assertEqual([m.market_id for m, _ in ranked], [3, 2, 1])

    def test_rank_one_jump_first(self):
        near, far = market(1, 23, a=20), market(2, 24, a=100)
        dodec, far_dodec = market(3, 10, a=100), market(4, 24, a=100)
        dodec.risky = far_dodec.risky = True

        def ids(avoid):
            return [m.market_id for m, _ in ca.rank_markets([far_dodec, far, dodec, near], {'a': 100}, 100, 23.7, avoid)]
        self.assertEqual(ids(True), [1, 3, 2, 4])
        self.assertEqual(ids(False)[:2], [3, 1])
        self.assertFalse(ca.CONSTRUCTION_CONFIG['Construction_AvoidDodec'])

    def test_what_is_worth_a_check(self):
        def ids(avoid=True, **kw):
            old, dodec = market(1, kw.pop('distance', 18), a=kw.pop('stock', 100)), market(2, 10, a=100)
            old.old, dodec.risky = True, True
            for k, v in kw.items():
                setattr(old, k, v)
            return [m.market_id for m, _ in ca.rank_markets([dodec, old], {'a': 100}, 100, 23.7, avoid, True)]
        self.assertEqual(ids(), [1, 2])
        self.assertEqual(ids(on_planet=True), [1, 2])  # Only found with planetary ports allowed
        for kw in ({'distance': 24}, {'stock': 49}, {'risky': True}):
            self.assertEqual(ids(**kw), [2])
        self.assertEqual(set(ids(avoid=False, risky=True)), {1, 2})  # An old Dodec is worth a check if Dodecs are fine
        old = market(1, a=100)
        old.old = True
        self.assertEqual(ca.rank_markets([old], {'a': 100}, 100, 23.7, True, False), [])

    def test_remembers_visits(self):
        def row(i, days, stock):
            when = ca.time.strftime('%Y-%m-%dT%H:%M:%S.000Z', ca.time.gmtime(ca.time.time() - days * 86400))
            return {'marketId': i, 'stationName': 'A', 'systemName': 'S', 'stationType': 'Orbis', 'distance': 5,
                    'maxLandingPadSize': 3, 'distanceToArrival': 10, 'stock': stock, 'updatedAt': when}
        rows = [row(1, 121, 500), row(2, 1, 500)]
        with tempfile.TemporaryDirectory() as folder:
            finder = ca.MarketFinder(os.path.join(folder, 'x.json'))
            with mock.patch.object(finder, '_get_exports', side_effect=lambda *a: rows), \
                    mock.patch.object(finder, '_get_position', return_value=None):
                def find(check=True, days=7):
                    return {m.market_id: (m.old, m.stock) for m in finder.find(
                        'Sol', {'steel': 50}, 3, 50, 2000, days, site_system='Sol', check_old=check)}
                found = finder.find('Sol', {'steel': 50}, 3, 50, 2000, 7, site_system='Sol', check_old=True)
                self.assertEqual([(m.old, round(m.days)) for m in found], [(True, 121), (False, 1)])
                finder.record_visit(found[0], {'steel': 70, 'gold': 5}, 'Sol')
                self.assertEqual(find()[1], (False, {'steel': 70}))
                rows = [row(2, 1, 500)]  # Too old for a normal search, but we were there
                self.assertEqual(find(False)[1], (False, {'steel': 70}))
                now = ca.time.time()
                with mock.patch.object(ca.time, 'time', return_value=now + 8 * 86400):
                    self.assertNotIn(1, find(False))

    def test_remembers_what_is_left(self):
        with tempfile.TemporaryDirectory() as folder:
            finder = ca.MarketFinder(os.path.join(folder, 'x.json'))
            axon = market(1, steel=936)
            other = {'marketId': 2, 'stationName': 'B', 'systemName': 'S', 'stationType': 'Orbis', 'distance': 5,
                     'maxLandingPadSize': 3, 'distanceToArrival': 10, 'stock': 500}
            with mock.patch.object(finder, '_get_exports', side_effect=lambda *a: [dict(other)]), \
                    mock.patch.object(finder, '_get_position', return_value=None):
                def stock(after_secs):
                    with mock.patch.object(ca.time, 'time', return_value=now + after_secs):
                        return [m.stock for m in finder.find('Sol', {'steel': 5000, 'aluminium': 5000}, 3, 50, 2000, 7,
                                                             site_system='Sol') if m.market_id == 1]
                now = ca.time.time()
                finder.record_visit(axon, {'steel': 936, 'aluminium': 1409}, 'Sol', {'steel': 936, 'aluminium': 321})
                self.assertEqual(stock(60), [{'steel': 936, 'aluminium': 321}])
                self.assertEqual(stock(ca.RESTOCK_SECS + 60), [{'steel': 936, 'aluminium': 1409}])
                saved = finder._read_saved()  # Written by an older version
                del saved['visits']['1']['left']
                finder._write_saved(saved)
                self.assertEqual(stock(60), [{'steel': 936, 'aluminium': 1409}])

        game = FakeGame({'steel': 100}, [market(1, steel=1000)])
        self.assertIn('everything it needs', game.run())
        self.assertEqual(game.left, [None, {'steel': 900}])

    def test_exact_distance_from_site(self):
        row = {'marketId': 9, 'stationName': 'A', 'systemName': 'S', 'stationType': 'Dodec', 'distance': 24, 'stock': 500,
               'maxLandingPadSize': 3, 'distanceToArrival': 10, 'systemX': 0, 'systemY': 0, 'systemZ': 23.6}
        finder = ca.MarketFinder()
        with mock.patch.object(finder, '_get_exports', return_value=[row]), mock.patch.object(
                finder, '_request', return_value={'systemX': 0, 'systemY': 0, 'systemZ': 0}) as request:
            for _ in range(2):
                found = finder.find('Near', {'steel': 50}, 3, 50, 2000, 7, site_system='Site')[0]
            self.assertEqual((found.distance, found.risky), (23.6, True))
            request.assert_called_once()
            request.side_effect = MarketSearchError('Down')
            self.assertEqual(finder.find('Near', {'steel': 50}, 3, 50, 2000, 7, site_system='Other')[0].distance, 24)

    def test_loaded_jump_range(self):
        # A real ship. The range agrees with the fuel it used on loaded and empty jumps.
        loadout = {'UnladenMass': 1925.899902, 'CargoCapacity': 1088, 'MaxJumpRange': 31.884659,
                   'FuelCapacity': {'Main': 128.0, 'Reserve': 1.11},
                   'Modules': [{'Slot': 'FrameShiftDrive', 'Item': 'int_hyperdrive_overcharge_size7_class4', 'On': True},
                               {'Slot': 'Slot06_Size5', 'Item': 'int_guardianfsdbooster_size5', 'On': True}]}
        self.assertAlmostEqual(get_loaded_jump_range(loadout), 23.7, 1)
        self.assertAlmostEqual(get_loaded_jump_range({**loadout, 'CargoCapacity': 0}), 30.69, 1)
        self.assertIsNone(get_loaded_jump_range({}))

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

    def test_uses_saved_results_if_the_service_is_down(self):
        row = {'marketId': 1, 'stationName': 'A', 'systemName': 'S', 'stationType': 'Coriolis', 'stock': 500,
               'maxLandingPadSize': 3, 'distanceToArrival': 10, 'distance': 30}
        good = SimpleNamespace(status_code=200, json=lambda: [row], raise_for_status=lambda: None)
        down = ca.requests.RequestException('500')
        with tempfile.TemporaryDirectory() as folder:
            file = os.path.join(folder, 'markets.json')

            def find(finder, needs, max_distance=50, **kw):
                return [m.market_id for m in finder.find('Sol', needs, 3, max_distance, 2000, 7, **kw)]
            with mock.patch.object(ca.requests, 'get', return_value=good):
                finder = ca.MarketFinder(file)
                self.assertEqual(find(finder, {'steel': 50}), [1])
                self.assertIsNone(finder.saved_from)
            with mock.patch.object(ca.requests, 'get', side_effect=down) as get:
                finder = ca.MarketFinder(file)  # After a restart
                self.assertEqual(find(finder, {'steel': 50, 'water': 5}, site_system='Sol'), [1])
                self.assertIsNotNone(finder.saved_from)
                self.assertEqual(get.call_count, 2)  # Both sources once, not again for each commodity
                self.assertEqual(find(finder, {'steel': 50}, 20), [])  # Too far away
                with self.assertRaisesRegex(MarketSearchError, 'no saved results'):
                    find(finder, {'water': 50})
                now = ca.time.time()
                with mock.patch.object(ca.time, 'time', return_value=now + 8 * 24 * 3600):
                    with self.assertRaisesRegex(MarketSearchError, 'no saved results'):  # Too old
                        find(finder, {'steel': 50})
            with mock.patch.object(ca.requests, 'get', return_value=good):
                finder._down_until = {}  # Works again
                find(finder, {'steel': 50})
                self.assertIsNone(finder.saved_from)

    def test_market_sources(self):
        spansh = {'market_id': 2, 'name': 'B', 'system_name': 'S', 'type': 'Dodec Starport', 'has_large_pad': True,
                  'distance_to_arrival': 10, 'distance': 5.5, 'system_x': 3, 'system_y': 4, 'system_z': 0,
                  'market': [{'commodity': 'Water', 'supply': 9}, {'commodity': 'Marine Equipment', 'supply': 700}]}
        ardent = {'marketId': 1, 'stationName': 'A', 'systemName': 'S', 'stationType': 'Coriolis', 'stock': 500,
                  'maxLandingPadSize': 3, 'distanceToArrival': 10, 'distance': 30}
        down, sent = set(), []

        def reply(data):
            return SimpleNamespace(status_code=200, json=lambda: data, raise_for_status=lambda: None)

        def get(url, **kw):
            if any(url.startswith(x) for x in down):
                raise ca.requests.RequestException('500')
            if 'spansh' in url:
                return reply({'values': ['Water', 'Marine Equipment']})
            return reply([ardent] if url.endswith('exports') else [])

        def post(url, **kw):
            if ca.SPANSH_URL in down:
                raise ca.requests.RequestException('500')
            sent.append(kw['json'])
            return reply({'count': 1, 'results': [spansh], 'reference': {'x': 0, 'y': 0, 'z': 0}})

        def find(primary):
            finder = ca.MarketFinder('no such folder/x.json')
            with mock.patch.object(ca.requests, 'get', get), mock.patch.object(ca.requests, 'post', post):
                return finder.find('Sol', {'marinesupplies': 50}, 3, 50, 2000, 7, site_system='Sol',
                                   primary=primary)[0], finder.sources_used
        self.assertEqual((find('Ardent')[0].market_id, find('Ardent')[1]), (1, {'Ardent'}))
        market, used = find('Spansh')
        self.assertEqual((market.market_id, market.distance, market.stock, market.risky, used),
                         (2, 5.0, {'marinesupplies': 700}, True, {'Spansh'}))
        self.assertEqual(sent[0]['filters']['market'][0]['name'], 'Marine Equipment')
        self.assertNotIn('Planetary Port', sent[0]['filters']['type']['value'])
        down.add(ca.ARDENT_URL)
        self.assertEqual(find('Ardent')[0].market_id, 2)
        down.clear()
        down.add(ca.SPANSH_URL)
        self.assertEqual(find('Spansh')[0].market_id, 1)

    def test_shows_the_source(self):
        assist = ConstructionAssist(FakeGame({}, []), lambda *a: None)
        finder = assist.finder
        finder.sources_used = {'Ardent'}
        self.assertIn('from Ardent, as chosen', assist.source_text())
        finder.sources_used = {'Spansh'}
        self.assertIn('Ardent does not work. Fallback: market data from Spansh', assist.source_text())
        assist.ap.config['Construction_MarketSource'] = 'Spansh'
        self.assertIn('from Spansh, as chosen', assist.source_text())
        finder.sources_used, finder.saved_from = set(), 1.0
        self.assertIn('Fallback: saved market data', assist.source_text())

    def test_unknown_system(self):
        unknown = SimpleNamespace(status_code=404)
        with mock.patch.object(ca.requests, 'get', return_value=unknown), \
                mock.patch.object(ca.requests, 'post', return_value=unknown):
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

    def test_time_left_without_planet_ports(self):
        # CMM Composite is only made on planets: without planetary ports it is not part of the time left
        p = ca.Progress(started=1000, needs={'steel': 3000, 'water': 1000, 'cmmcomposite': 50000})
        self.assertEqual(p.reachable(), {'steel': 3000, 'water': 1000})
        with mock.patch.object(ca.time, 'time', return_value=1500):
            p.add_delivery(1000)
        with mock.patch.object(ca.time, 'time', return_value=2500):
            p.add_delivery(1000)
        self.assertEqual(p.secs_left(), 4000)
        p.planet_ports = True
        self.assertEqual(p.reachable(), p.needs)
        self.assertEqual(p.secs_left(), 54000)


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


class TestCommodityName(unittest.TestCase):
    """ The panel on the right wraps long names, and only the first line is read. """
    NAMES = ['Micro Controllers', 'Medical Diagnostic Equipment', 'Land Enrichment Systems', 'Platinum', 'Platinum Alloy',
             'Advanced Medicines', 'Basic Medicines']

    def test_first_line_of_long_name(self):
        from EDStationServicesInShip import match_commodity_name
        self.assertEqual(match_commodity_name('MEDICALDIAGNOSTIC', self.NAMES), 'Medical Diagnostic Equipment')

    def test_whole_name_wins_over_longer_name(self):
        from EDStationServicesInShip import match_commodity_name
        self.assertEqual(match_commodity_name('PLATINUM', self.NAMES), 'Platinum')
        self.assertEqual(match_commodity_name('PLATINUMALLOY', self.NAMES), 'Platinum Alloy')

    def test_unchanged(self):
        from EDStationServicesInShip import match_commodity_name
        self.assertEqual(match_commodity_name('MICROCONTROLLERS', self.NAMES), 'Micro Controllers')
        self.assertEqual(match_commodity_name('BASICIMEDICINES', self.NAMES), 'Basic Medicines')
        self.assertEqual(match_commodity_name('XYZ', self.NAMES), '')
        self.assertEqual(match_commodity_name('', self.NAMES), '')


if __name__ == '__main__':
    unittest.main()
