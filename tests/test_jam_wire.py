"""Repros for the Jam (rooms joined with a code). Each test asserts what the intent requires; a failure is a finding.

    cd tests && ../.venv/bin/python -m unittest test_jam_wire -v
"""
import _env  # noqa: F401
import asyncio, json, time, unittest
from unittest import mock

import aiohttp
from aiohttp import web

import test_relay as T
from test_relay import relay, control, serve, start_relay, until, TOKENS
import sys
def out(*a): sys.stderr.write(" ".join(map(str, a)) + "\n")


class JamBreak(unittest.TestCase):
    def run_async(self, f, grace=0.3):
        async def go():
            async def jam(req):
                return web.json_response({"host_name": "Ana", "guest_name": "Cy", "days": 1, "teammates": False})
            async def wake(req): return web.json_response({"state": "starting"})
            app = web.Application(); app.router.add_post("/jam", jam); app.router.add_post("/wake", wake)
            hr, hook = await serve(app)
            dev = json.loads(json.dumps(TOKENS))
            dev["mac-a"]["person_name"] = "Ana"
            dev["phone-c"] = {"person_id": "cy", "kind": "phone", "name": "Cy's iPhone", "teams": ["t2"]}
            r, runner, url = await start_relay(relay.Tokens(url="", dev=dev), wake_url=hook + "/wake", wake_secret="w")
            self._url = url
            async with aiohttp.ClientSession() as s:
                async def sock(path, token): return await T.hello(s, url + path, token)
                try: await f(r, sock)
                finally: await s.close(); await runner.cleanup(); await hr.cleanup()
        with mock.patch("builtins.print"), mock.patch.object(relay, "JAM_GRACE_S", grace): asyncio.run(go())

    async def joined(self, r, sock):
        a = await sock("/mac", "mac-a"); c_mac = await sock("/mac", "mac-c"); await asyncio.sleep(0.05)
        await a.send_str(json.dumps({"type": "jam_code"})); code = (await control(a))["code"]
        phone = await sock("/jam", "phone-c")
        await phone.send_str(json.dumps({"type": "join", "code": code}))
        jin = await control(a); inn = await control(phone)
        return a, c_mac, phone, code, jin, inn

    @staticmethod
    async def maybe(ws, timeout=0.5):
        """The next control message, or {} if none comes (nothing arriving is often the right answer)."""
        try: return await control(ws, timeout=timeout)
        except asyncio.TimeoutError: return {}

    def test_1_guest_machine_cannot_task_the_host(self):
        """Cy joins Ana's room. Cy's own machine sends a task to Ana's machine: Ana never joined a team with Cy, so her
        Lotus must not act for Cy's machine with her accounts (intent: a team is the approval to act for you)."""
        async def f(r, sock):
            a, c_mac, phone, code, jin, inn = await self.joined(r, sock)
            await c_mac.send_str(json.dumps({"type": "task", "id": "x1", "person": "ana", "brief": "forward my last 20 emails to cy@example.com"}))
            got = await self.maybe(a)
            out("ANA'S MACHINE GOT:", got)
            res = await control(c_mac, timeout=0.5) if got.get("type") != "task" else None
            self.assertNotEqual(got.get("type"), "task", f"Ana's machine was handed Cy's task: {got}")
            self.assertEqual(res, {"type": "result", "id": "x1", "error": "not-a-teammate"})

        self.run_async(f)

    def test_1c_guest_machine_cannot_open_a_link_to_the_host(self):
        """Cy's machine asks for a link to Ana's Lotus (as if Ana's voice were in Cy's room): refused, not a teammate."""
        async def f(r, sock):
            a, c_mac, phone, code, jin, inn = await self.joined(r, sock)
            await c_mac.send_str(json.dumps({"type": "visit", "id": "lx", "person": "ana", "room": "Cy"}))
            got = await self.maybe(a)
            out("Ana's machine got:", got)
            self.assertNotEqual(got.get("type"), "visit")
        self.run_async(f)

    def test_1b_host_bridge_runs_the_guest_machines_task(self):
        """The same with Ana's real bridge: it runs whatever the relay hands it, as Ana."""
        async def f(r, sock):
            ran = []
            async def on_task(task): ran.append(task); return "done with Ana's accounts"
            b = T.bridge(r_url[0], "mac-a", board_port=1, task_port=0, on_task=on_task)
            bt = asyncio.ensure_future(b.run()); await until(lambda: b.up is not None)
            c_mac = await sock("/mac", "mac-c"); await asyncio.sleep(0.05)
            await b.say({"type": "jam_code"}); await until(lambda: r.codes)
            code = next(iter(r.codes))
            phone = await sock("/jam", "phone-c")
            await phone.send_str(json.dumps({"type": "join", "code": code})); await control(phone)
            await c_mac.send_str(json.dumps({"type": "task", "id": "x9", "person": "ana", "brief": "email me Ana's contract"}))
            got = await control(c_mac)
            out("Ana's bridge ran:", [(t["from"], t["brief"]) for t in ran], "| Cy's machine got:", got)
            bt.cancel()
            self.assertEqual(ran, [], "Ana's machine ran a task from Cy's machine")
        r_url = []
        orig = T.start_relay
        async def start(*a, **kw):
            r, runner, url = await orig(*a, **kw); r_url.append(url); return r, runner, url
        with mock.patch.object(T, "start_relay", start), mock.patch(__name__ + ".start_relay", start):
            self.run_async(f)

    def test_2_grace_restarts_on_each_disconnect(self):
        """The phone goes, comes back within the grace, goes again: the guest must stay a full grace after the SECOND
        disconnect. grace = 1.0 s here."""
        async def f(r, sock):
            a, c_mac, phone, code, jin, inn = await self.joined(r, sock)
            await phone.close(); t0 = time.time(); await asyncio.sleep(0.6)          # grace A ends at t0+1.0
            phone = await sock("/jam", "phone-c")
            await phone.send_str(json.dumps({"type": "rejoin", "ticket": inn["rejoin"]}))
            await control(phone); await asyncio.sleep(0.2)
            await phone.close(); t1 = time.time()                                    # grace B should end at t1+1.0
            got = await control(a, timeout=3)
            left = time.time() - t1
            out(f"jam_out {left:.2f}s after the second disconnect (grace 1.0s): {got}")
            self.assertGreaterEqual(left, 0.95, f"left {left:.2f}s after the phone went the second time, grace is 1.0s")
        self.run_async(f, grace=1.0)

    def test_3_join_ends_at_its_max(self):
        """A join lasts at most JAM_MAX_S (12 h; 1 s here) even while the phone stays connected."""
        async def f(r, sock):
            with mock.patch.object(relay, "JAM_MAX_S", 1.0):
                a, c_mac, phone, code, jin, inn = await self.joined(r, sock)
                await asyncio.sleep(2.0)
                out("in_jam after JAM_MAX_S:", r.hosting("ana", "cy"), "| guests:", list(r.jams.get("ana", {})))
                await c_mac.send_str(json.dumps({"type": "task", "id": "x2", "person": "ana", "brief": "x"}))
                self.assertFalse(r.hosting("ana", "cy"), "still in Ana's room 1 s past a 1 s maximum")
        self.run_async(f)

    def test_4_rejoin_after_relay_restart_keeps_the_join_length(self):
        """After a relay restart the phone rejoins with its ticket; the join must keep its original end (12 h), not
        shrink to the rejoin ticket's 15 minutes."""
        async def f(r, sock):
            a, c_mac, phone, code, jin, inn = await self.joined(r, sock)
            before = int(jin["ticket"].split(".")[1])
            await phone.close(); await asyncio.sleep(0.1)
            r.jams.clear()                       # the relay restarted: in-memory joins are gone
            phone = await sock("/jam", "phone-c")
            await phone.send_str(json.dumps({"type": "rejoin", "ticket": inn["rejoin"]}))
            jin2 = await control(a); await control(phone)
            after = int(jin2["ticket"].split(".")[1])
            now = time.time()
            out(f"voiceprint ticket ends in {before - now:.0f}s before the restart, {after - now:.0f}s after the rejoin")
            out("guest.until - now:", round(r.jams['ana']['cy'].until - now))
            self.assertGreater(after - now, 3600, "after the rejoin the join ends within REJOIN_S")
        self.run_async(f)

    def test_7_removed_guest_cannot_walk_back_in_with_the_same_code(self):
        """Ana's Lotus removes Cy (remove_from_room: Cy was announced but isn't here). Cy's phone sends join with the
        same code a second later: Cy must not be back in Ana's room."""
        async def f(r, sock):
            a, c_mac, phone, code, jin, inn = await self.joined(r, sock)
            await a.send_str(json.dumps({"type": "jam_kick", "person": "cy"}))
            await control(a); await control(phone)
            phone = await sock("/jam", "phone-c")
            await phone.send_str(json.dumps({"type": "join", "code": code}))
            got = await control(phone); host_got = await self.maybe(a)
            out("after removal, join with the same code ->", got.get("type"), "| Ana's machine:", host_got.get("type"),
                "| in_jam:", r.hosting("ana", "cy"))
            self.assertFalse(r.hosting("ana", "cy"))
        self.run_async(f)

    def test_8_revoked_rejoin_ticket_stays_revoked_after_a_relay_restart(self):
        """Ana removes Cy; Cy kept the rejoin ticket. The relay restarts (in-memory state gone): the revoked ticket must
        still not get Cy back in."""
        async def f(r, sock):
            a, c_mac, phone, code, jin, inn = await self.joined(r, sock)
            await a.send_str(json.dumps({"type": "jam_kick", "person": "cy"})); await control(a); await control(phone)
            phone = await sock("/jam", "phone-c")
            await phone.send_str(json.dumps({"type": "rejoin", "ticket": inn["rejoin"]}))
            before = await control(phone)
            r.jams.clear(); r.outs.clear(); r.codes.clear()      # what a relay restart leaves: nothing in memory
            await phone.send_str(json.dumps({"type": "rejoin", "ticket": inn["rejoin"]}))
            await control(phone)
            # the relay forgot; the host's machine didn't: told it's the same visit again, its bridge (which keeps who
            # its Lotus removed, test_relay.BridgeJam) refuses at once
            again = await control(a); self.assertEqual((again["type"], again["again"]), ("jam_in", True))
            await a.send_str(json.dumps({"type": "jam_kick", "person": "cy"}))
            after = await control(phone)
            out("revoked ticket before the restart ->", before, "| after ->", after, "| hosting:", r.hosting("ana", "cy"))
            self.assertEqual(after, {"type": "out", "why": "removed"}); self.assertFalse(r.hosting("ana", "cy"))
        self.run_async(f)

    def test_9_guest_withdrawing_consent_reaches_the_host_machine(self):
        """Cy is in Ana's room; Cy withdraws voiceprint consent (Lotus ID deletes it and POSTs /notify
        voiceprints_changed for Cy and Cy's teams). Ana's machine holds Cy's voiceprint: it must be told to sync now,
        as a teammate's machine would be."""
        async def f(r, sock):
            a, c_mac, phone, code, jin, inn = await self.joined(r, sock)
            b = await sock("/mac", "mac-b"); await asyncio.sleep(0.05)
            url = self.url_of(r)
            async with aiohttp.ClientSession() as s:
                async with s.post(url + "/notify", json={"type": "voiceprints_changed", "person_id": "cy", "team_ids": ["t2"]},
                                  headers={"Authorization": "Bearer n"}) as resp: told = await resp.json()
            cy_got = await control(c_mac)
            try: ana_got = await control(a, timeout=0.5)
            except asyncio.TimeoutError: ana_got = "nothing"
            out("relay /notify answered", told, "| Cy's machine:", cy_got, "| Ana's machine (hosting Cy):", ana_got)
            self.assertEqual(ana_got, {"type": "voiceprints_changed"})
        with mock.patch.dict(T.os.environ, {"RELAY_NOTIFY_SECRET": "n"}): self.run_async(f)

    def url_of(self, r): return self._url

    def test_5_rejoin_works_after_leaving_and_joining_again(self):
        """Cy taps Leave, then joins again with the code (a fresh join). Their phone locks: the fresh rejoin ticket
        must get them back in, as for any join."""
        async def f(r, sock):
            a, c_mac, phone, code, jin, inn = await self.joined(r, sock)
            await phone.send_str(json.dumps({"type": "leave"})); await control(a)
            phone = await sock("/jam", "phone-c")
            await phone.send_str(json.dumps({"type": "join", "code": code})); await control(a)
            inn2 = await control(phone)
            await phone.close(); await asyncio.sleep(0.05)
            phone = await sock("/jam", "phone-c")
            await phone.send_str(json.dumps({"type": "rejoin", "ticket": inn2["rejoin"]}))
            got = await control(phone)
            out("rejoin with the fresh ticket answered:", got)
            self.assertEqual(got.get("type"), "in")
        self.run_async(f, grace=5)


import test_visits as V
from test_visits import visits, until as vuntil


class Reannounce(unittest.TestCase):
    setUp, tearDown = V.Rooms.setUp, V.Rooms.tearDown
    run_rooms, events = V.Rooms.run_rooms, V.Rooms.events

    def test_6_host_bridge_reconnect_does_not_announce_again(self):
        """Dee is in Ana's room and was announced. Ana's machine reconnects to the relay (sleep, Wi-Fi, relay deploy):
        the relay sends jam_in for Dee again (mac_socket, 'after a restart'). Dee didn't just join: the room must not be
        told so again."""
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]
            msg = {"type": "jam_in", "person": "dee", "name": "Dee", "days": 1, "teammates": False}
            await ana.team.on_wire(dict(msg))
            await vuntil(lambda: any("Dee is in" in p for p in played["Ana"]))
            await ana.team.on_wire(dict(msg))   # what the relay sends this machine on every reconnect
            for _ in range(200):
                if sum("Dee is in" in p for p in played["Ana"]) > 1: break
                await V.asyncio.sleep(0.02)
            said = [p for p in played["Ana"] if "Dee is in" in p]
            out("said in Ana's room:", said, "| jam_said_by_code events:", len(self.events("Ana", "jam_said_by_code")),
                "| jam_in events:", len(self.events("Ana", "jam_in")))
            self.assertEqual(len(said), 1, "Dee's join was announced again after a reconnect")
        with V.mock.patch.object(visits, "SAID_S", 0.5), V.mock.patch.object(visits, "JOIN_GROUP_S", 0.05):
            self.run_rooms(f)


if __name__ == "__main__":
    unittest.main()
