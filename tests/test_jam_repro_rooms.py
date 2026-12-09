"""Repros for rooms joined with a code, end to end on localhost: the real relay (with its secret, so joins are real),
real bridges, real listener Rooms and visits.Team, each person's Lotus a few lines of Python (test_visits.Brain), a fake
voice. Every join here is a real one: the host's Lotus asks the relay for the code (Team.room_code), a phone token opens
/jam and sends `join`.
Run: cd tests && $PY -m unittest -v test_jam_repro_rooms
"""
import _env  # noqa: F401
import asyncio, json, os, sys, time, unittest
from unittest import mock

import aiohttp
from aiohttp import web

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT); sys.path.insert(0, os.path.join(ROOT, "relay"))
import listener, relay, relay_bridge, visits
import test_visits as tv
from test_board_pcm import free_port
from test_relay import control, hello, serve, start_relay, until


def out(*a): sys.__stdout__.write(" ".join(str(x) for x in a) + "\n"); sys.__stdout__.flush()


class JamRooms(unittest.TestCase):
    setUp, tearDown, turns, linked = tv.Rooms.setUp, tv.Rooms.tearDown, tv.Rooms.turns, tv.Rooms.linked

    def events(self, name, kind):
        try: return tv.Rooms.events(self, name, kind)
        except FileNotFoundError: return []

    def run_jam(self, f, up=("Ana", "Ben", "Cy", "Dee"), names=None, jam_status=200):
        """f(rooms, say, played, sent, join, bridges, rl). `join(host, token)` is a real join; `names`: what Lotus ID's
        /cloud/jam says the guest is called (their own display name)."""
        async def go():
            rooms, sent, tasks, bridges = {}, [], [], {}
            played = {n: [] for n in tv.PEOPLE}
            async def jam(req):
                b = await req.json()
                if jam_status != 200: return web.json_response({}, status=jam_status)
                return web.json_response({"host_name": b["host"].title(), "guest_name": (names or {}).get(b["guest"], b["guest"].title()),
                                          "days": 1, "teammates": False, "suggest_team": False})
            async def wake(req): return web.json_response({"state": "starting"})
            app = web.Application(); app.router.add_post("/jam", jam); app.router.add_post("/wake", wake)
            hr, hook = await serve(app)
            dev = json.loads(json.dumps(tv.TOKENS))
            for t in dev.values(): t["person_name"] = t["person_id"].title()   # relay.identity() always carries it
            for p in ("ben", "dee"): dev[f"phone-{p}"] = {"person_id": p, "kind": "phone", "name": "Phone", "teams": dev[f"mac-{p}"]["teams"], "person_name": p.title()}
            rl, runner, url = await start_relay(relay.Tokens(url="", dev=dev), wake_url=hook + "/wake", wake_secret="w")
            async def start(name):
                port = free_port()
                br = bridges[name] = relay_bridge.Bridge(token=f"mac-{name.lower()}", relay=url.replace("http", "ws"), board_key="k",
                                                         task_port=port, status=os.path.join(self.tmp, f"bw-{name}.json"))
                rooms[name] = tv.make_room(name, port, self.tmp, played[name], sent)
                tasks.append(asyncio.ensure_future(br.run())); await until(lambda: br.up is not None)
                tasks.append(asyncio.ensure_future(rooms[name].team.wire.run())); await until(lambda: rooms[name].team.wire.ws is not None)
            for name in up: await start(name)
            n = [0]
            async def say(where, who, text, guest=None, top=0.7, conv="c1"):
                n[0] += 1
                ln = {"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "who": who, "pid": (who or "").lower() or None, "text": text, "conv": conv, "top": top}   # heard now
                if guest: ln["guest"] = guest
                r = rooms[where]; r.voice_at = time.time() - 1
                r.stamp({"end": time.time()})
                await r.on_line(ln)
            async with aiohttp.ClientSession() as s:
                async def join(host, token):
                    code = await rooms[host].team.room_code()
                    # what the host's sync writes once they're in: Lotus ID marks the guest (and names them apart from
                    # the team). Written first here, since this harness shares one file and Dee is in it from the start.
                    from test_teammate import voiceprints
                    voiceprints(listener.speaker.VOICEPRINTS, list(tv.PEOPLE.items()),   # a teammate is never a guest there
                                guests={p for p in [token.split("-", 1)[1]] if tv.TOKENS[f"mac-{p}"]["teams"] != tv.TOKENS[f"mac-{host.lower()}"]["teams"]})
                    phone = await hello(s, url + "/jam", token)
                    await phone.send_str(json.dumps({"type": "join", "code": code}))
                    got = await control(phone)
                    await until(lambda: any(e for e in self.events(host, "jam_in")))
                    return phone, got
                try: await f(rooms, say, played, sent, join, bridges, rl)
                finally:
                    await tv.close_rooms(tasks, rooms)
                    await s.close(); await runner.cleanup(); await hr.cleanup()
        asyncio.run(go())

    # 1 -------------------------------------------------------------------------------------------------------------
    def test_1_the_hosts_lotus_answers_in_the_guests_own_room(self):
        """Dee joined Ana's room. Now Dee's own machine sends Ana's Lotus a request (here: a line Dee's machine says
        is Ana's voice, in Dee's own room). Ana never joined Dee's room and shares no team with Dee."""
        async def f(rooms, say, played, sent, join, bridges, rl):
            dee = rooms["Dee"]
            await say("Dee", "Ana", "Lotus, read me my latest mail.")
            await until(lambda: "ana" in dee.team.links and dee.team.links["ana"].state == "gone")
            out("before the join, Dee's machine -> Ana's Lotus:", dee.team.links["ana"].state, "| Ana's Lotus was sent:", self.turns(sent, "Ana"))
            dee.team.links.pop("ana")
            phone, got = await join("Ana", "phone-dee"); out("Dee's phone joins Ana's room:", got["type"])
            await asyncio.sleep(0.5); played["Dee"].clear()
            await say("Dee", "Ana", "Lotus, read me my latest mail.")
            await until(lambda: any("answer" in p for p in played["Dee"])); await asyncio.sleep(0.3)
            out("after the join, Ana's Lotus was sent:", [t.splitlines()[0][:60] + " ... " + t.splitlines()[-1] for t in self.turns(sent, "Ana")])
            out("and its answer was sent to Dee's machine, which played:", played["Dee"])
            self.assertEqual([t for t in self.turns(sent, "Ana") if "latest mail" in t], [], "the host's Lotus took a turn from the guest's machine")
        self.run_jam(f)

    # 2 -------------------------------------------------------------------------------------------------------------
    def test_2_a_guest_with_the_hosts_name_gets_the_hosts_requests(self):
        """Dee's display name in Lotus ID is "Ana" (anyone may take any name: test_jam_repro_lotusid shows Lotus ID allows it
        and what file the host's machine then syncs). The file here is named by Lotus ID's own rule (speaker.room_names)."""
        async def f(rooms, say, played, sent, join, bridges, rl):
            from test_teammate import voiceprints
            vp = listener.speaker.VOICEPRINTS   # Ana's own, her teammate Ben's, and the guest's (appended last, as device_voiceprints does)
            voiceprints(vp, [("Ana", "ana"), ("Ben", "ben"), ("Ana", "dee")], guests={"dee"})
            os.utime(vp, (time.time() + 5, time.time() + 5))
            out("host's synced voiceprints (name, person):", listener.people(vp))
            out("listener.teammates() on the host's machine:", listener.teammates(me="ana"))
            phone, got = await join("Ana", "phone-dee"); out("the guest joins:", got["type"])
            await say("Ana", "Ana", "Lotus, read me the email from my lawyer.")   # the host's own voice, named by her own voiceprint
            await until(lambda: self.turns(sent, "Dee"))
            await asyncio.sleep(0.3)
            out("the host's own Lotus was sent:", [t.splitlines()[-1] for t in self.turns(sent, "Ana") if "lawyer" in t])
            out("the guest's Lotus was sent:", [t.splitlines()[-1] for t in self.turns(sent, "Dee")])
            self.assertEqual(self.turns(sent, "Dee"), [], "the host's request went to the guest's Lotus")
        self.run_jam(f, names={"dee": "Ana"})

    # 3 -------------------------------------------------------------------------------------------------------------
    def test_3a_control_the_code_says_who_joined_when_lotus_doesnt(self):
        async def f(rooms, say, played, sent, join, bridges, rl):
            await join("Ana", "phone-dee"); await asyncio.sleep(4)
            out("nobody speaks after the join. Ana's room played:", played["Ana"], "| jam_said_by_code:", len(self.events("Ana", "jam_said_by_code")))
            self.assertTrue(any("Dee is in" in p for p in played["Ana"]))
        with mock.patch.object(visits, "SAID_S", 2), mock.patch.object(visits, "JOIN_GROUP_S", 0.05): self.run_jam(f)

    def test_3b_the_guests_own_lotus_answering_them_counts_as_the_announcement(self):
        async def f(rooms, say, played, sent, join, bridges, rl):
            await join("Ana", "phone-dee"); await asyncio.sleep(0.5)
            await say("Ana", "Dee", "Lotus, what's on my list?")   # the guest speaks within the 25 s (3 s here)
            await asyncio.sleep(8)
            out("Ana's room played:", played["Ana"], "| jam_said_by_code:", len(self.events("Ana", "jam_said_by_code")))
            self.assertTrue(any("Dee is in" in p for p in played["Ana"]), "the room was never told Dee joined")
        with mock.patch.object(visits, "SAID_S", 3), mock.patch.object(visits, "JOIN_GROUP_S", 0.05): self.run_jam(f)

    def test_3c_the_canned_one_moment_counts_as_the_announcement(self):
        """Dee's machine is asleep (a hosted Lotus waking), so the room's code says "One moment, Dee. I'm getting your Lotus." and nothing else."""
        async def f(rooms, say, played, sent, join, bridges, rl):
            await join("Ana", "phone-dee")
            await say("Ana", "Dee", "Lotus, what's on my list?")
            await asyncio.sleep(6)
            out("Ana's room played:", played["Ana"], "| jam_said_by_code:", len(self.events("Ana", "jam_said_by_code")))
            self.assertTrue(any("Dee is in" in p for p in played["Ana"]), "the room was never told Dee joined")
        with mock.patch.object(visits, "SAID_S", 2), mock.patch.object(visits, "JOIN_GROUP_S", 0.05): self.run_jam(f, up=("Ana", "Ben", "Cy"))

    # 4 -------------------------------------------------------------------------------------------------------------
    def test_4_words_said_before_the_join_reach_the_guests_lotus(self):
        """A conversation nobody's voiceprint has named yet is held in Room.waiting and written to the notebook when a
        named voice first speaks in it. If the guest joins in between, those lines land after the guest's mark."""
        async def f(rooms, say, played, sent, join, bridges, rl):
            ana = rooms["Ana"]
            await say("Ana", None, "The alarm code for the office is four four one nine.", conv="c2")
            await say("Ana", None, "And the offer to Globex is two million, keep that quiet.", conv="c2")
            out("before the join, notebook entries:", len(ana.team.notebook.entries), "| held in Room.waiting:", len(ana.waiting))
            await join("Ana", "phone-dee")
            out("Dee joins. Dee's mark in the notebook:", ana.team.notebook.sent.get("dee"))
            await say("Ana", "Ana", "Right, where were we.", conv="c2")
            await say("Ana", "Dee", "Lotus, what's on my list?", conv="c2")
            await until(lambda: self.turns(sent, "Dee"))
            first = self.turns(sent, "Dee")[0]
            out("Dee's Lotus was sent:"); [out("   ", l) for l in first.splitlines()[1:]]
            self.assertNotIn("four four one nine", first, "words said before the join were sent to the guest's Lotus")
        with mock.patch.object(visits, "SAID_S", 30): self.run_jam(f)

    # 5 -------------------------------------------------------------------------------------------------------------
    def test_5_every_reconnect_of_the_hosts_machine_announces_the_guest_again(self):
        async def f(rooms, say, played, sent, join, bridges, rl):
            await join("Ana", "phone-dee")
            await until(lambda: any("Dee is in" in p for p in played["Ana"])); await asyncio.sleep(0.3)
            out("after the join, Ana's room played:", played["Ana"])
            for i in (1, 2):
                await bridges["Ana"].up.close()   # the host machine's socket to the relay drops and comes back (wifi, a relay deploy)
                await until(lambda: sum("Dee is in" in p for p in played["Ana"]) > i)
                await asyncio.sleep(3)
            out("after two reconnects of Ana's bridge, Ana's room played:", played["Ana"])
            out("notes to Ana's Lotus:", sum("just joined this room" in t for t in self.turns(sent, "Ana")), "times 'Dee just joined this room'")
            self.assertEqual(sum("Dee is in" in p for p in played["Ana"]), 1, "the same join was announced again")
        with mock.patch.object(visits, "SAID_S", 1), mock.patch.object(visits, "JOIN_GROUP_S", 0.05): self.run_jam(f)

    # 6 -------------------------------------------------------------------------------------------------------------
    def test_6_a_teammate_who_joins_while_lotus_id_is_unreachable_is_treated_as_a_stranger(self):
        """Ben is on Ana's team. He taps Join a room while the relay can't reach Lotus ID's /cloud/jam (500 here)."""
        async def f(rooms, say, played, sent, join, bridges, rl):
            ana = rooms["Ana"]
            await say("Ana", "Ana", "Lotus, what's first today?"); await until(lambda: len(played["Ana"]) == 1)
            await say("Ana", "Ben", "Morning."); await self.linked(ana, "Ben")
            phone, got = await join("Ana", "phone-ben")
            out("Ben (a teammate) joins with the code:", got["type"], "| Ana's Lotus holds him as a guest:", ana.team.guests)
            await phone.send_str(json.dumps({"type": "leave"})); await until(lambda: not ana.team.guests)
            out("Ben's phone leaves. Ben's link in Ana's room:", ana.team.links.get("ben"), "| Ana's Lotus is told:", ana.pending[-1][1] if ana.pending else "nothing")
            self.assertIn("ben", ana.team.links, "a teammate's link was dropped")
        with mock.patch.object(visits, "SAID_S", 30): self.run_jam(f, jam_status=500)

    def test_6b_a_guest_who_becomes_a_teammate_while_in_the_room(self):
        """Dee joins Ana's room with the code, then accepts the team invite (the "Make a team" card) while still there:
        Lotus ID now says they share team t1 (the relay's recheck reads it). Later Dee's phone leaves."""
        async def f(rooms, say, played, sent, join, bridges, rl):
            ana = rooms["Ana"]
            phone, got = await join("Ana", "phone-dee")
            await say("Ana", "Dee", "Hello."); await self.linked(ana, "Dee")
            for t in ("mac-dee", "phone-dee"): rl.tokens.dev[t]["teams"] = ["t2", "t1"]
            for c in list(rl.conns): c.poke.set()
            await asyncio.sleep(0.5)
            # the relay saw the team change and told Ana's machine to sync (teams_moved); that sync no longer marks Dee a guest
            from test_teammate import voiceprints
            voiceprints(listener.speaker.VOICEPRINTS, list(tv.PEOPLE.items()))
            out("Dee is on Ana's team now. Relay: share a team =", bool(set(rl.mac_of("ana").who["teams"]) & set(rl.mac_of("dee").who["teams"])))
            await phone.send_str(json.dumps({"type": "leave"})); await until(lambda: not ana.team.guests)
            out("Dee's phone leaves the join. Dee's link in Ana's room:", ana.team.links.get("dee"), "| Ana's Lotus is told:", ana.pending[-1][1] if ana.pending else "nothing")
            self.assertIn("dee", ana.team.links, "a teammate's link was dropped")
        with mock.patch.object(visits, "SAID_S", 30): self.run_jam(f)


if __name__ == "__main__":
    unittest.main()
