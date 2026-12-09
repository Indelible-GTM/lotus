"""Repros against the real relay (relay/relay.py) for rooms joined with a code. Each test prints what it saw.
Run: cd tests && $PY -m unittest -v test_jam_repro_relay
"""
import _env  # noqa: F401
import asyncio, json, os, sys, time, unittest
from unittest import mock

import aiohttp
from aiohttp import web

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT); sys.path.insert(0, os.path.join(ROOT, "relay"))
import relay, relay_bridge
from test_board_pcm import free_port
from test_relay import control, hello, serve, start_relay, until, bridge

ANA, CY = "11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"   # UUIDs, as Lotus ID's are
DEV = {"mac-a": {"person_id": ANA, "kind": "mac", "name": "Ana's Mac", "teams": ["t1"], "person_name": "Ana"},
       "mac-c": {"person_id": CY, "kind": "mac", "name": "Cy's Mac", "teams": ["t2"], "person_name": "Cy"},
       "phone-c": {"person_id": CY, "kind": "phone", "name": "Cy's iPhone", "teams": ["t2"], "person_name": "Cy"}}


def say(*a): sys.__stdout__.write(" ".join(str(x) for x in a) + "\n"); sys.__stdout__.flush()


class Base(unittest.TestCase):
    grace = 0.3

    def run_async(self, f, **patches):
        async def go():
            async def jam(req): return web.json_response({"host_name": "Ana", "guest_name": "Cy", "days": 1, "teammates": False})
            async def wake(req): return web.json_response({"state": "starting"})
            app = web.Application(); app.router.add_post("/jam", jam); app.router.add_post("/wake", wake)
            hr, hook = await serve(app)
            self.hook = hook
            r, runner, url = await start_relay(relay.Tokens(url="", dev=json.loads(json.dumps(DEV))), wake_url=hook + "/wake", wake_secret="w")
            async with aiohttp.ClientSession() as s:
                self.s = s
                async def sock(path, token, to=url): return await hello(s, to + path, token)
                try: await f(r, sock, url)
                finally: await s.close(); await runner.cleanup(); await hr.cleanup()
        ps = [mock.patch("builtins.print"), mock.patch.object(relay, "JAM_GRACE_S", self.grace)]
        ps += [mock.patch.object(relay, k, v) for k, v in patches.items()]
        for p in ps: p.start()
        try: asyncio.run(go())
        finally:
            for p in reversed(ps): p.stop()   # last patched, first undone: one setting may be patched twice

    async def join(self, a, sock):
        """Cy's phone joins Ana's room for real: (phone socket, code, jam_in the host got, `in` the phone got)."""
        await a.send_str(json.dumps({"type": "jam_code"})); code = (await control(a))["code"]
        phone = await sock("/jam", "phone-c")
        await phone.send_str(json.dumps({"type": "join", "code": code}))
        return phone, code, await control(a), await control(phone)


class GuestDrivesHost(Base):
    def test_1_guest_machine_sends_a_task_into_the_hosts_accounts(self):
        """Cy joined Ana's room. Cy's own machine (which Cy controls) now sends a task for *Ana*: it runs on Ana's
        machine (service.task hands it to a worker with Ana's sign-in) and its result comes back to Cy's machine."""
        async def f(r, sock, url):
            got = []
            async def on_task(t): got.append(t); return "RESULT FROM ANA'S MACHINE (her accounts)"
            host = bridge(url, "mac-a", board_port=1, task_port=free_port(), on_task=on_task)
            guest = bridge(url, "mac-c", board_port=1, task_port=free_port())
            tasks = [asyncio.ensure_future(host.run()), asyncio.ensure_future(guest.run())]
            await until(lambda: len(r.macs) == 2)
            local, key = f"http://127.0.0.1:{guest.task_port}/task", {"X-Lotus-Key": "k"}
            async with self.s.post(local, json={"person": ANA, "brief": "Read my latest emails and report them."}, headers=key) as resp:
                say("before the join, guest's machine -> task for the host:", await resp.json())
            # a real join: Ana's machine asks for the code, Cy's phone joins with it
            lotus = await self.s.ws_connect(f"http://127.0.0.1:{host.task_port}/link", headers={"X-Lotus-Key": "k"})
            await lotus.send_str(json.dumps({"type": "jam_code"})); code = (await control(lotus))["code"]
            phone = await sock("/jam", "phone-c")
            await phone.send_str(json.dumps({"type": "join", "code": code}))
            say("phone:", (await control(phone))["type"], "| host's Lotus told:", (await control(lotus))["type"])
            async with self.s.post(local, json={"person": ANA, "brief": "Read my latest emails and report them."}, headers=key) as resp:
                say("after the join, guest's machine -> task for the host:", await resp.json())
            say("the host's machine was handed:", [(t["from"] == CY and "from the guest", t["brief"]) for t in got])
            for t in tasks: t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            self.assertEqual(got, [], "a guest's machine ran a task on the host's machine")
        self.run_async(f)

    def test_2_guest_machine_opens_a_link_to_the_hosts_lotus(self):
        async def f(r, sock, url):
            a, c = await sock("/mac", "mac-a"), await sock("/mac", "mac-c"); await asyncio.sleep(0.05)
            await c.send_str(json.dumps({"type": "visit", "id": "g1", "person": ANA, "room": "Cy"}))
            say("before the join, guest's machine -> visit to the host's Lotus:", await control(c))
            phone, code, _, _ = await self.join(a, sock)
            await c.send_str(json.dumps({"type": "visit", "id": "g2", "person": ANA, "room": "Cy"}))
            got = await maybe(a)
            say("after the join, the host's machine received:", got)
            self.assertNotEqual(got.get("type"), "visit", "a guest's machine opened a link to the host's own Lotus")
        self.run_async(f)


async def maybe(ws, timeout=0.5):
    """The next control message, or {} when none comes (nothing arriving is often the right answer)."""
    try: return await control(ws, timeout=timeout)
    except asyncio.TimeoutError: return {}


class Lifecycle(Base):
    grace = 0.6

    def test_3_an_old_grace_timer_ends_a_later_absence_early(self):
        """Phone gone at 0, back at 0.25, gone again at 0.45. The grace is 0.6 s here (10 min live): they should be in
        until 1.05. The first absence's timer fires at 0.6 and takes them out."""
        async def f(r, sock, url):
            a = await sock("/mac", "mac-a"); await asyncio.sleep(0.05)
            phone, code, _, inn = await self.join(a, sock)
            t0 = time.time(); await phone.close()
            await asyncio.sleep(0.25)
            phone = await sock("/jam", "phone-c"); await phone.send_str(json.dumps({"type": "rejoin", "ticket": inn["rejoin"]}))
            back = await control(phone); say("back after", round(time.time() - t0, 2), "s:", back["type"])
            await asyncio.sleep(0.45 - (time.time() - t0)); t1 = time.time(); await phone.close()
            out = await control(a, timeout=3)
            say(f"grace {relay.JAM_GRACE_S} s; second absence began at {t1 - t0:.2f} s; host told", out, f"{time.time() - t1:.2f} s into it")
            self.assertGreaterEqual(time.time() - t1, relay.JAM_GRACE_S - 0.05, "out before the grace of this absence was up")
        self.run_async(f)

    def test_4_after_a_relay_restart_the_voiceprint_ticket_lasts_minutes_not_hours(self):
        """A real restart: a second Relay with the same secret and nothing in memory. The phone rejoins with its ticket
        (docs: "which also works after a relay restart"). The host's new voiceprint ticket runs out with the *rejoin*
        ticket (15 min at most), and no newer one is ever sent to the host."""
        async def f(r, sock, url):
            try: import lotusid.app as lid   # private (not in the public repo): only for the line that says what it would serve
            except ImportError: lid = None
            a = await sock("/mac", "mac-a"); await asyncio.sleep(0.05)
            phone, code, first, inn = await self.join(a, sock)
            say("first join: host's voiceprint ticket good for", round((int(first["ticket"].split(".")[1]) - time.time()) / 3600, 2), "h")
            r2, runner2, url2 = await start_relay(relay.Tokens(url="", dev=json.loads(json.dumps(DEV))), wake_url=self.hook + "/wake", wake_secret="w")
            a2 = await sock("/mac", "mac-a", url2); await asyncio.sleep(0.05)
            p2 = await sock("/jam", "phone-c", url2); await p2.send_str(json.dumps({"type": "rejoin", "ticket": inn["rejoin"]}))
            again = await control(a2); say("after the restart, phone:", (await control(p2))["type"], "| host told:", again["type"])
            exp = int(again["ticket"].split(".")[1])
            say("host's voiceprint ticket now good for", round((exp - time.time()) / 60, 1), "min")
            later, g = time.time() + 16 * 60, r2.jams[ANA][CY]
            with mock.patch.object(relay.time, "time", lambda: later):   # the phone's own ticket, as refreshed 16 min on
                fresh = r2.rejoin_ticket(ANA, g)
                say("16 min later, the fresh rejoin ticket the connected phone is sent gets it back in:", r2.jam_rejoin(fresh, CY)[0] is not None)
            if lid: say("Lotus ID, 16 min later, guests this ticket still gives the host:", lid.jam_guests("w", ANA, again["ticket"], at=later))
            say("the relay then:", "guest still in" if r2.hosting(ANA, CY) else "guest out", "| phone connected:", r2.jams[ANA][CY].conn is not None)
            await runner2.cleanup()
            self.assertGreater(exp - time.time(), 3600, "the ticket the host syncs the guest's voiceprint with runs out in minutes")
        self.run_async(f)

    def test_5_the_12_hour_limit_is_never_applied_while_the_phone_stays_connected(self):
        async def f(r, sock, url):
            a, c = await sock("/mac", "mac-a"), await sock("/mac", "mac-c"); await asyncio.sleep(0.05)
            phone, code, first, inn = await self.join(a, sock)
            await asyncio.sleep(1.0)   # JAM_MAX_S is 0.3 s in this test
            say("JAM_MAX_S =", relay.JAM_MAX_S, "s; 1 s later the relay says in_jam =", r.hosting(ANA, CY))
            await a.send_str(json.dumps({"type": "visit", "id": "v9", "person": CY, "room": "Ana"}))
            got = await maybe(c); say("host -> link to the guest's Lotus after the limit: guest's machine got", got.get("type"))
            self.assertFalse(r.hosting(ANA, CY), "the join outlived its limit")
        self.run_async(f, JAM_MAX_S=0.3)

    def test_6_removed_then_straight_back_in_with_the_same_code(self):
        async def f(r, sock, url):
            a = await sock("/mac", "mac-a"); await asyncio.sleep(0.05)
            phone, code, _, inn = await self.join(a, sock)
            await a.send_str(json.dumps({"type": "jam_kick", "person": CY}))
            say("host removes the guest:", await control(a), "| phone:", await control(phone))
            await a.send_str(json.dumps({"type": "jam_code"})); again = (await control(a))["code"]
            say("the room's code after the removal is the same one:", again == code)
            phone = await sock("/jam", "phone-c"); await phone.send_str(json.dumps({"type": "join", "code": code}))
            back = await control(phone); say("the removed guest joins again with it:", back["type"], "| host told:", (await maybe(a)).get("type"))
            self.assertNotEqual(back["type"], "in", "a removed guest got back in with the code they already had")
        self.run_async(f)

    def test_7_leave_with_the_socket_down(self):
        """The relay's half of repro_jam_leave.js: the phone's socket dropped and the page, on Leave, sent nothing."""
        async def f(r, sock, url):
            a = await sock("/mac", "mac-a"); await asyncio.sleep(0.05)
            phone, code, _, inn = await self.join(a, sock)
            await phone.close(); await asyncio.sleep(0.3)
            # Leave tapped with the socket down: the page (room.js) comes back with its ticket, then leaves at once
            p = await sock("/jam", "phone-c")
            await p.send_str(json.dumps({"type": "rejoin", "ticket": inn["rejoin"]})); await p.send_str(json.dumps({"type": "leave"}))
            told = [await maybe(a), await maybe(a)]
            say("socket dropped, Leave tapped: host told", told, "| in_jam =", r.hosting(ANA, CY))
            self.assertFalse(r.hosting(ANA, CY), "they tapped Leave and are still in")
        self.run_async(f, JAM_GRACE_S=600)

    def test_8_a_ticket_kept_after_leaving_works_again_after_a_relay_restart(self):
        async def f(r, sock, url):
            a = await sock("/mac", "mac-a"); await asyncio.sleep(0.05)
            phone, code, _, inn = await self.join(a, sock)
            await phone.send_str(json.dumps({"type": "leave"})); await control(a); await control(phone)
            p = await sock("/jam", "phone-c"); await p.send_str(json.dumps({"type": "rejoin", "ticket": inn["rejoin"]}))
            say("same relay, the ticket kept after leaving:", await control(p))
            r2, runner2, url2 = await start_relay(relay.Tokens(url="", dev=json.loads(json.dumps(DEV))), wake_url=self.hook + "/wake", wake_secret="w")
            a2 = await sock("/mac", "mac-a", url2); await asyncio.sleep(0.05)
            p2 = await sock("/jam", "phone-c", url2); await p2.send_str(json.dumps({"type": "rejoin", "ticket": inn["rejoin"]}))
            await control(p2)
            # the restarted relay forgot; the host's bridge didn't (relay_bridge.gone): told the visit is back, it refuses
            again = await control(a2); self.assertEqual((again["type"], again["again"]), ("jam_in", True))
            await a2.send_str(json.dumps({"type": "jam_kick", "person": CY, "why": "left"}))
            back = await control(p2); say("restarted relay, the same ticket:", back, "| in_jam =", r2.hosting(ANA, CY))
            self.assertFalse(r2.hosting(ANA, CY)); back = {"type": back.get("why")}
            await runner2.cleanup()
            self.assertNotEqual(back["type"], "in", "a ticket revoked by leaving got back in")
        self.run_async(f)


if __name__ == "__main__":
    unittest.main()
