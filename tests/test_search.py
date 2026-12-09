"""Search over conversations. Run: python3 -m unittest discover -s tests"""
import contextlib
import io
import json
import os
import unittest
from unittest import mock

import helpers  # noqa: F401  (puts lib/ on the path)
from helpers import link, SESSION, SESSION2, TetherTestCase
from tetherlib import ai, backups, core, herdr, search, store


class Searching(TetherTestCase):
    def setUp(self):
        super().setUp()
        self.claude = os.path.join(self.dir, "claude")
        self.bk = os.path.join(self.dir, "bk")
        for patcher in (mock.patch.dict(os.environ, {"TETHER_BACKUP_DIR": self.bk}),
                        mock.patch.object(store, "_claude_home", return_value=self.claude),
                        mock.patch.object(backups, "live_home", return_value=self.claude)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def transcript(self, session, turns, home=None):
        path = os.path.join(home or self.claude, "projects", "p", session + ".jsonl")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            for role, text in turns:
                f.write(json.dumps({"type": role, "message": {"content": text}}) + "\n")
            # things that must never be searched or sent anywhere
            f.write(json.dumps({"type": "user", "isMeta": True, "message": {"content": "META SECRETWORD"}}) + "\n")
            f.write(json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "content": "TOOLOUTPUT SECRETWORD"}]}}) + "\n")
            f.write(json.dumps({"type": "user", "message": {"content": "<system-reminder>SECRETWORD</system-reminder>"}}) + "\n")
        return path

    SUMMARY = ("This session is being continued from a previous conversation that ran out of context. The summary below covers the earlier portion.\n"
               "Summary:\n1. Primary Request and Intent: Overall project: a kafka retry policy for the billing consumer. More detail follows here.\n"
               "2. Key Technical Concepts: grafana dashboards, settings popups and everything else that came up.")

    def doc(self, path, space="S"):
        return {"agent": "claude", "path": path, "src": os.path.basename(path)[:-6], "session": os.path.basename(path)[:-6], "space": space,
                "state": "open", "tab": "", "last_used": ""}

    def test_core_recognises_a_compaction_summary_and_a_continue_note_and_names_what_the_summary_is_about(self):
        self.assertEqual(core.carried_kind(self.SUMMARY), "compaction")
        self.assertEqual(core.carried_kind("[The first 14 messages of this conversation were left out when it was moved from copilot to claude.]"), "continued")
        self.assertIsNone(core.carried_kind("why is the dashboard empty"))
        self.assertEqual(core.compaction_gist(self.SUMMARY), "Overall project: a kafka retry policy for the billing consumer.")
        self.assertEqual(core.compaction_gist("This session is being continued from a previous conversation, nothing else"), "")

    def test_a_session_that_starts_with_a_summary_is_titled_by_what_it_is_about(self):
        self.transcript(SESSION, [("user", self.SUMMARY), ("assistant", "ok"), ("user", "now add the tests")])
        self.assertEqual(backups.session_title("claude", SESSION), "Overall project: a kafka retry policy for the billing consumer.")
        self.transcript(SESSION2, [("user", "[The first 4 messages of this conversation were left out when it was moved from copilot to claude.]"),
                                   ("assistant", "ok"), ("user", "what is the lag on the orders topic")])
        self.assertEqual(backups.session_title("claude", SESSION2), "what is the lag on the orders topic")

    def test_a_summary_is_a_weak_hint_and_never_counts_as_words_the_person_typed(self):
        recap = self.transcript(SESSION, [("user", self.SUMMARY), ("assistant", "ok")])
        typed = self.transcript(SESSION2, [("user", "a kafka retry policy for the billing consumer"), ("assistant", "ok")])
        rows = search.lexical_rank(search.query_terms("kafka retry billing"), [self.doc(recap, "recap"), self.doc(typed, "typed")])
        self.assertEqual([r["space"] for r in rows], ["typed", "recap"], "what was typed outranks a recap of it")
        self.assertGreater(rows[1]["score"], 0, "but the recap still finds the session")
        self.assertTrue(all(sn["text"] for sn in rows[1]["snippets"]))

    def test_the_ai_digest_says_what_a_compacted_session_is_about_and_shows_what_was_asked_not_the_boilerplate(self):
        path = self.transcript(SESSION, [("user", self.SUMMARY), ("assistant", "ok"), ("user", "now add the tests")])
        (row,) = search.lexical_rank(["kafka"], [self.doc(path)])
        digest = search._digest(1, row)
        self.assertIn("about: Overall project: a kafka retry policy for the billing consumer.", digest)
        self.assertIn("first asked: now add the tests", digest)
        self.assertNotIn("This session is being continued", digest.split("matched")[0])

    def run_ai_search(self, docs, replies, query="moving image"):
        calls = []

        def fake(prompt, model, budget=2):
            calls.append((prompt, model))
            return replies(prompt), 0.01

        out = io.StringIO()
        with mock.patch.object(search, "search_corpus", return_value=docs), mock.patch.object(ai, "ask_claude", side_effect=fake), contextlib.redirect_stdout(out):
            search.search_cmd([*query.split(), "--rank", "--json"])
        return json.loads(out.getvalue()), calls

    def test_the_ai_search_first_widens_the_description_so_a_conversation_worded_differently_reaches_the_ranker(self):
        web = self.transcript(SESSION, [("user", "the balance card has an animation that plays for a second"), ("assistant", "it uses a css transition")])
        decoy = self.transcript(SESSION2, [("user", "moving the image files into another folder"), ("assistant", "use mv")])
        docs = [self.doc(web, "Web"), self.doc(decoy, "Files")]
        self.assertEqual([r["space"] for r in search.lexical_rank(search.query_terms("moving image"), docs)], ["Files"], "the words alone miss it")

        def replies(prompt):
            if "Description:" in prompt:
                return '["animation", "animated", "motion", "gif", "moving"]'
            ids = {}
            for line in prompt.splitlines():
                if line.startswith("["):
                    ids[line.split("space: ")[1].split()[0]] = int(line[1:line.index("]")])
            return json.dumps([{"id": ids["Web"], "score": 90, "why": "an animation"}, {"id": ids["Files"], "score": 5, "why": "moving files"}])

        out, calls = self.run_ai_search(docs, replies)
        self.assertEqual([r["space"] for r in out["results"]], ["Web", "Files"])
        self.assertEqual(out["expanded"], ["animation", "animated", "motion", "gif"], "words already in the description are not repeated")
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][1], "haiku", "the widening step uses the cheap model")
        self.assertNotIn("balance card", calls[0][0], "it sends the search text only, never conversation text")
        self.assertAlmostEqual(out["cost_usd"], 0.02)

    def test_if_widening_fails_the_ai_search_goes_on_with_the_words_as_typed(self):
        decoy = self.transcript(SESSION2, [("user", "moving the image files into another folder"), ("assistant", "use mv")])

        def replies(prompt):
            if "Description:" in prompt:
                raise core.TetherError("the AI step failed")
            return '[{"id": 1, "score": 40, "why": "files"}]'

        out, calls = self.run_ai_search([self.doc(decoy, "Files")], replies)
        self.assertEqual((out["expanded"], [r["space"] for r in out["results"]]), ([], ["Files"]))

    def test_a_words_search_makes_no_ai_call_at_all(self):
        decoy = self.transcript(SESSION2, [("user", "moving the image files into another folder"), ("assistant", "use mv")])
        calls = []
        out = io.StringIO()
        with mock.patch.object(search, "search_corpus", return_value=[self.doc(decoy, "Files")]), \
                mock.patch.object(ai, "ask_claude", side_effect=lambda *a, **k: calls.append(a)), contextlib.redirect_stdout(out):
            search.search_cmd(["moving", "image", "--json"])
        self.assertEqual(calls, [])
        self.assertEqual(json.loads(out.getvalue())["expanded"], [])

    def test_only_what_was_said_is_read(self):
        path = self.transcript(SESSION, [("user", "hello kafka"), ("assistant", "lag is the consumer")])
        self.assertEqual(search.readable_turns("claude", path), [("user", "hello kafka"), ("assistant", "lag is the consumer")])
        cop = os.path.join(self.dir, "events.jsonl")
        with open(cop, "w") as f:
            f.write(json.dumps({"type": "user.message", "data": {"content": "copilot question", "transformedContent": "<x>"}}) + "\n")
            f.write(json.dumps({"type": "tool.execution_start", "data": {"content": "NOPE"}}) + "\n")
            f.write(json.dumps({"type": "assistant.message", "data": {"content": ""}}) + "\n")
            f.write(json.dumps({"type": "assistant.message", "data": {"content": "copilot answer"}}) + "\n")
        self.assertEqual(search.readable_turns("copilot", cop), [("user", "copilot question"), ("assistant", "copilot answer")])

    def test_keyword_ranking_prefers_rare_terms_phrases_and_partial_words(self):
        a = self.transcript(SESSION, [("user", "why is the grafana dashboard empty"), ("assistant", "the datasource is wrong")])
        b = self.transcript(SESSION2, [("user", "the dashboard for billing"), ("assistant", "ok")])
        docs = [{"agent": "claude", "path": a, "src": SESSION, "session": SESSION, "space": "A", "state": "open", "tab": "", "last_used": ""},
                {"agent": "claude", "path": b, "src": SESSION2, "session": SESSION2, "space": "B", "state": "open", "tab": "", "last_used": ""}]
        terms = search.query_terms("which grafana dashboard was empty?")
        self.assertEqual(terms, ["grafana", "dashboard", "empty"])
        rows = search.lexical_rank(terms, docs)
        self.assertEqual([r["space"] for r in rows], ["A", "B"])
        self.assertEqual(rows[0]["score"], 100)
        self.assertNotIn("SECRETWORD", json.dumps([r["snippets"] for r in rows]))
        self.assertEqual([r["space"] for r in search.lexical_rank(["grafan"], docs)], ["A"], "partial words match")
        self.assertEqual(search.lexical_rank(["zzz"], docs), [])

    def test_a_possessive_or_a_short_word_does_not_flood_the_results(self):
        # "Acme's" used to give "acme" and "s"; "s" is inside nearly every word, so it decided the ranking.
        self.assertEqual(search.query_terms("Acme's US partner"), ["acme", "us", "partner"])
        self.assertEqual(search.query_terms("Acme’s US partner"), ["acme", "us", "partner"], "a typographic apostrophe too")
        self.assertEqual(search.query_terms("a"), ["a"], "a query of nothing but one letter still searches")
        a = self.transcript(SESSION, [("user", "the US partner for acme"), ("assistant", "ok")])
        b = self.transcript(SESSION2, [("user", "status of the business, it is used a lot"), ("assistant", "yes")])
        c = self.transcript("33333333-3333-4333-8333-333333333333", [("user", "partner partner partner partner"), ("assistant", "ok")])
        docs = [{"agent": "claude", "path": p, "src": s, "session": s, "space": n, "state": "open", "tab": "", "last_used": ""}
                for p, s, n in ((a, SESSION, "A"), (b, SESSION2, "B"), (c, "33333333-3333-4333-8333-333333333333", "C"))]
        terms = ["acme", "us", "partner"]
        rows = search.lexical_rank(terms, docs)
        self.assertEqual([r["space"] for r in rows], ["A", "C"], "'us' is not found inside 'status', 'business' or 'used'; "
                         "all the words rank above one word said often")
        self.assertIn("US partner", rows[0]["snippets"][0]["text"])
        self.assertEqual([r["space"] for r in search.lexical_rank(["us"], docs)], ["A"], "a short word matches as a whole word")
        self.assertEqual([r["space"] for r in search.lexical_rank(["stat"], docs)], ["B"], "a longer term still matches inside a word")

    def corpus(self, scopes, live_ids=("spOPEN",)):
        self.write_state({"spOPEN": {"name": "o", "terminals": {"t1": link(session=SESSION)}},
                          "spCLOSED": {"name": "c", "terminals": {"t2": link(session=SESSION2)}}})
        live = [{"id": i, "name": "o", "tabs": []} for i in live_ids]
        with mock.patch.object(herdr, "herdr_ls", return_value=live):
            return {(d["state"], d["session"]): d for d in search.search_corpus(scopes)}

    def test_scopes_pick_open_and_closed_spaces(self):
        self.transcript(SESSION, [("user", "x")])
        self.transcript(SESSION2, [("user", "y")])
        self.assertEqual(set(self.corpus(["open", "closed"])), {("open", SESSION), ("closed", SESSION2)})
        self.assertEqual(set(self.corpus(["open"])), {("open", SESSION)})
        self.assertEqual(set(self.corpus(["closed"])), {("closed", SESSION2)})

    def test_backup_is_searched_only_when_the_agent_lost_it_or_the_space_was_deleted(self):
        bkhome = os.path.join(self.bk, "claude")
        self.transcript(SESSION, [("user", "live copy")])
        self.transcript(SESSION, [("user", "backup copy of a live one")], home=bkhome)       # same session: not a second doc
        self.transcript(SESSION2, [("user", "only in the backup")], home=bkhome)           # swept from the agent: searched, from the backup
        docs = self.corpus(["open", "closed"])
        self.assertFalse(docs[("open", SESSION)]["via_backup"])
        self.assertTrue(docs[("closed", SESSION2)]["via_backup"])
        self.assertEqual(len(docs), 2, "a live session's backup is not searched again")
        # a deleted space: in the manifest, not linked
        gone = "99999999-aaaa-bbbb-cccc-000000000000"
        self.transcript(gone, [("user", "deleted space talk")], home=bkhome)
        with open(os.path.join(self.bk, "manifest.json"), "w") as f:
            json.dump({"spaces": {"spGONE": {"name": "gone", "backed_up": "2026-01-01T00:00:00+00:00",
                                              "links": [{"agent": "claude", "session": gone, "tab_name": "t"}]}}}, f)
        self.assertNotIn(("deleted", gone), self.corpus(["open", "closed"]))
        self.assertEqual(self.corpus(["deleted"])[("deleted", gone)]["space"], "gone")

    def test_ai_steps_rank_and_read_with_a_mocked_claude(self):
        a = self.transcript(SESSION, [("user", "grafana dashboard"), ("assistant", "done")])
        b = self.transcript(SESSION2, [("user", "grafana alerts"), ("assistant", "done")])
        docs = [{"agent": "claude", "path": a, "src": SESSION, "session": SESSION, "space": "A", "state": "open", "tab": "", "last_used": "2026-01-01"},
                {"agent": "claude", "path": b, "src": SESSION2, "session": SESSION2, "space": "B", "state": "closed", "tab": "", "last_used": "2026-01-02"}]
        rows = search.lexical_rank(["grafana"], docs)
        prompts = []

        def fake(prompt, model):
            prompts.append(prompt)
            if "ranks" in prompt or "rank past" in prompt:
                return 'Sure: [{"id": 2, "score": 90, "why": "alerts"}, {"id": 1, "score": 10, "why": "no"}]', 0.01
            return '{"score": 77, "why": "it matches", "quote": "grafana alerts"}', 0.02
        with mock.patch.object(ai, "ask_claude", side_effect=fake):
            ranked, cost = search.rank_with_ai("alerts question", rows, "sonnet")
            self.assertEqual([r["space"] for r in ranked], ["B", "A"])
            self.assertEqual((ranked[0]["score"], ranked[0]["why"]), (90, "alerts"))
            deep, dcost = search.deep_read("alerts question", ranked[:1], "sonnet")
        self.assertEqual((deep[0]["score"], deep[0]["quote"]), (77, "grafana alerts"))
        self.assertEqual(prompts[0].count("[1]") + prompts[0].count("[2]"), 2)
        self.assertNotIn("SECRETWORD", "".join(prompts))
        with mock.patch.object(ai, "ask_claude", return_value=("not json at all", None)):
            with self.assertRaises(core.TetherError):
                search.rank_with_ai("q", rows, "sonnet")

    def run_search(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            search.search_cmd(list(args))
        return out.getvalue()

    def test_command_estimates_falls_back_to_recent_and_validates(self):
        self.transcript(SESSION, [("user", "grafana dashboard"), ("assistant", "done")])
        self.write_state({"spOPEN": {"name": "o", "terminals": {"t1": link(session=SESSION)}}})
        live = [{"id": "spOPEN", "name": "o", "tabs": []}]
        with mock.patch.object(herdr, "herdr_ls", return_value=live):
            out = json.loads(self.run_search("grafana", "--json"))
            self.assertEqual((out["tier"], out["corpus"], len(out["results"])), (1, 1, 1))
            self.assertGreater(out["estimate"]["rank_tokens"], 0)
            self.assertNotIn("path", out["results"][0])
            nothing = json.loads(self.run_search("zzzqqq", "--json"))
            self.assertEqual(nothing["results"], [])
            self.assertTrue(nothing["estimate"]["no_keyword_match"])
            with mock.patch.object(ai, "ask_claude", return_value=('[{"id": 1, "score": 55, "why": "recent"}]', 0.01)):
                ranked = json.loads(self.run_search("zzzqqq", "--rank", "--json"))
            self.assertTrue(ranked["fallback"])
            self.assertEqual(ranked["results"][0]["score"], 55)
            for bad in (["x", "--scope", "nope"], []):
                with self.assertRaises(SystemExit):
                    self.run_search(*bad)


if __name__ == "__main__":
    unittest.main()
