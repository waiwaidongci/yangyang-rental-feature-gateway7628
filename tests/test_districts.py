from service.domain import districts, workflow
from tests.test_context import ASK, Store


NAME = "garden"
GROUP = {
    "name": NAME, "revision": 1,
    "districts": [
        {"district": "garden-east", "search_count": 40, "landmarks": ["east-mall", "park"]},
        {"district": "garden-west", "search_count": 25, "landmarks": ["west-park", "park"]},
        {"district": "garden-south", "search_count": 2, "landmarks": ["south-park"]},
    ],
}
SEARCH = {"session": "r157", "name": NAME, "as_of": ASK["as_of"]}


class DistrictTest(Store):
    def setUp(self):
        super().setUp()
        workflow.ACTIONS["publish-district-group"](self.db, GROUP)

    def start(self, **extra):
        return workflow.ACTIONS["start-disambiguation"](self.db, {**SEARCH, **extra})

    def ask(self, number, landmark, nearby):
        return workflow.ACTIONS["answer-disambiguation"](
            self.db, {**SEARCH, "question": number, "landmark": landmark, "nearby": nearby})

    def test_start_lists_the_group_and_asks_the_first_planned_landmark(self):
        state = self.start()
        self.assertEqual(state["question"], {"number": 1, "landmark": "east-mall"})
        self.assertEqual([row["district"] for row in state["districts"]],
                         ["garden-east", "garden-west", "garden-south"])
        self.assertEqual([row["search_count"] for row in state["districts"]], [40, 25, 2])
        self.assertEqual(state["questions_answered"], 0)
        self.assertIsNone(state["resolved"])

    def test_answer_removes_impossible_districts_and_resolves_the_last_one(self):
        self.start()
        state = self.ask(1, "east-mall", True)
        self.assertEqual([row["district"] for row in state["districts"]], ["garden-east"])
        self.assertEqual(state["resolved"]["source"], "single")
        self.assertEqual(state["resolved"]["district"], "garden-east")
        self.assertEqual(state["resolved"]["sort_district"], "garden-east")
        self.assertIsNone(state["question"])

    def test_two_answers_can_still_leave_one_district(self):
        self.start()
        state = self.ask(1, "east-mall", False)
        self.assertEqual([row["district"] for row in state["districts"]],
                         ["garden-west", "garden-south"])
        self.assertEqual(state["question"]["number"], 2)
        landmark = state["question"]["landmark"]
        state = self.ask(2, landmark, True)
        self.assertEqual(state["resolved"]["district"], "garden-west")
        self.assertEqual(state["questions_answered"], 2)

    def test_single_member_group_resolves_with_district_share_on_start(self):
        self.record()
        self.record(event_id="outside", district="river")
        workflow.ACTIONS["publish-district-group"](self.db, {
            "name": "lone", "revision": 1,
            "districts": [{"district": "station", "search_count": 5, "landmarks": ["metro"]}],
        })
        state = self.start(name="lone")
        self.assertEqual(state["resolved"], {
            "district": "station", "source": "single", "sort_district": "station",
            "same_district_share": 0.5, "interaction_events": 2, "matched_events": 1,
        })
        self.assertIsNone(state["question"])
        self.assertFalse(state["defaulted"])

    def test_indistinguishable_group_uses_the_recorded_default_at_once(self):
        workflow.ACTIONS["publish-district-group"](self.db, {
            "name": "tied", "revision": 1, "default": "beta",
            "districts": [
                {"district": "alpha", "search_count": 30, "landmarks": []},
                {"district": "beta", "search_count": 10, "landmarks": []},
            ],
        })
        state = self.start(name="tied")
        self.assertEqual(state["resolved"]["district"], "beta")
        self.assertEqual(state["resolved"]["source"], "default")
        self.assertTrue(state["defaulted"])
        self.assertIsNone(state["question"])

    def test_default_applies_when_the_plan_cannot_split_the_group(self):
        workflow.ACTIONS["publish-district-group"](self.db, {
            "name": "shared", "revision": 1,
            "districts": [
                {"district": "alpha", "search_count": 30, "landmarks": ["one", "two"]},
                {"district": "beta", "search_count": 20, "landmarks": ["one", "two"]},
                {"district": "gamma", "search_count": 10, "landmarks": ["one"]},
            ],
        })
        data = {"session": "r157", "name": "shared", "as_of": ASK["as_of"]}
        state = workflow.ACTIONS["start-disambiguation"](self.db, data)
        answered = 0
        while state["question"]:
            answered += 1
            self.assertLessEqual(answered, 3)
            state = workflow.ACTIONS["answer-disambiguation"](
                self.db, {**data, "question": answered,
                          "landmark": state["question"]["landmark"], "nearby": True})
        self.assertEqual((state["resolved"]["source"], state["resolved"]["district"]),
                         ("default", "alpha"))
        self.assertTrue(state["defaulted"])
        self.assertEqual([row["district"] for row in state["districts"]],
                         ["alpha", "beta"])
        stale = workflow.ACTIONS["answer-disambiguation"](
            self.db, {**data, "question": len(state["answers"]) + 1,
                      "landmark": "one", "nearby": True})
        self.assertEqual((stale["accepted"], stale["reason"]), (False, "resolved"))
        self.assertEqual(stale["resolved"], state["resolved"])

    def test_answer_that_rules_out_every_district_falls_back_to_the_default(self):
        workflow.ACTIONS["publish-district-group"](self.db, {
            "name": "shared", "revision": 1,
            "districts": [
                {"district": "alpha", "search_count": 30, "landmarks": ["shared"]},
                {"district": "beta", "search_count": 10, "landmarks": ["shared"]},
            ],
        })
        data = {"session": "r157", "name": "shared", "as_of": ASK["as_of"]}
        workflow.ACTIONS["start-disambiguation"](self.db, data)
        state = workflow.ACTIONS["answer-disambiguation"](
            self.db, {**data, "question": 1, "landmark": "shared", "nearby": False})
        self.assertEqual((state["resolved"]["source"], state["resolved"]["district"]),
                         ("default", "alpha"))
        self.assertEqual(state["districts"], [])
        self.assertTrue(state["defaulted"])

    def test_old_answer_is_replayed_but_a_changed_one_cannot_override(self):
        self.start()
        self.assertTrue(self.ask(1, "east-mall", True)["accepted"])
        later = workflow.ACTIONS["read-disambiguation"](self.db, SEARCH)
        self.assertEqual(len(later["answers"]), 1)
        replay = self.ask(1, "east-mall", True)
        self.assertEqual((replay["accepted"], replay["replayed"], replay["reason"]),
                         (False, True, "already-answered"))
        self.assertEqual(len(replay["answers"]), 1)
        changed = self.ask(1, "east-mall", False)
        self.assertEqual((changed["accepted"], changed["reason"]),
                         (False, "first-answer-won"))
        self.assertEqual(changed["answers"], replay["answers"])
        self.assertEqual(changed["resolved"], replay["resolved"])

    def test_concurrent_clients_keep_the_first_committed_answer(self):
        self.start()
        first = self.ask(1, "east-mall", False)
        row = self.db.execute(
            "SELECT answers FROM rental_disambiguations WHERE session=? AND name=?",
            (SEARCH["session"], NAME)).fetchone()
        self.assertEqual(row["answers"], districts._encode(first["answers"]))
        second = self.ask(1, "east-mall", True)
        self.assertEqual(second["reason"], "first-answer-won")
        self.assertEqual(second["answers"], first["answers"])
        self.assertEqual(second["districts"], first["districts"])

    def test_question_sequence_and_landmark_must_match(self):
        self.start()
        with self.assertRaisesRegex(ValueError, "not been asked"):
            self.ask(2, "west-park", True)
        with self.assertRaisesRegex(ValueError, "does not match"):
            self.ask(1, "park", True)
        for bad in ({"nearby": 1}, {"nearby": "yes"}, {"landmark": "Bad Code"},
                    {"question": 0}, {"question": True}, {"question": 4}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                workflow.ACTIONS["answer-disambiguation"](self.db, {**SEARCH, **bad})

    def test_reads_are_scoped_by_session_and_name(self):
        with self.assertRaisesRegex(ValueError, "no disambiguation"):
            workflow.ACTIONS["read-disambiguation"](self.db, SEARCH)
        with self.assertRaisesRegex(ValueError, "unknown district group"):
            self.start(name="other")
        self.start()
        with self.assertRaisesRegex(ValueError, "no disambiguation"):
            workflow.ACTIONS["read-disambiguation"](self.db, {**SEARCH, "session": "r158"})
        reread = workflow.ACTIONS["read-disambiguation"](self.db, SEARCH)
        self.assertEqual(reread["question"], {"number": 1, "landmark": "east-mall"})

    def test_group_validation_and_revision_history(self):
        malformed = [
            {"districts": []},
            {"districts": [GROUP["districts"][0]] * 9},
            {"districts": [GROUP["districts"][0]] * 2},
            {"districts": [{"district": "x", "landmarks": ["METRO"]}]},
            {"districts": [{"district": "x", "landmarks": ["m", "m"]}]},
            {"districts": [{"district": "x", "search_count": True}]},
            {"districts": [{"district": "x", "landmarks": [f"l{i}" for i in range(9)]}]},
            {"districts": [{"district": letter, "landmarks": [f"{letter}{i}" for i in range(6)]}
                           for letter in "abc"]},
            {"default": "missing"},
        ]
        for extra in malformed:
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                workflow.ACTIONS["publish-district-group"](self.db, {**GROUP, **extra})
        with self.assertRaisesRegex(ValueError, "consecutive"):
            workflow.ACTIONS["publish-district-group"](self.db, {**GROUP, "revision": 3})
        same = workflow.ACTIONS["publish-district-group"](self.db, GROUP)
        self.assertEqual(same["revision"], 1)
        revised = [{**GROUP["districts"][0], "search_count": 41}, *GROUP["districts"][1:]]
        with self.assertRaisesRegex(ValueError, "different contract"):
            workflow.ACTIONS["publish-district-group"](self.db, {**GROUP, "districts": revised})
        newer = workflow.ACTIONS["publish-district-group"](
            self.db, {**GROUP, "revision": 2, "districts": revised})
        self.assertEqual(newer["districts"][0]["search_count"], 41)
        self.assertEqual(self.start()["group_revision"], 2)

    def test_whole_group_is_distinguishable_in_three_and_each_district_is_asked(self):
        workflow.ACTIONS["publish-district-group"](self.db, {
            "name": "three", "revision": 1,
            "districts": [
                {"district": "popular", "search_count": 100, "landmarks": ["shared", "only-a"]},
                {"district": "middle", "search_count": 50, "landmarks": ["shared", "only-b"]},
                {"district": "rare", "search_count": 1, "landmarks": ["shared", "only-c"]},
            ],
        })
        payload = districts._latest_group(self.db, "three")
        self.assertTrue(payload["distinguishable"])
        self.assertEqual(len(payload["plan"]), 2)
        self.assertEqual(districts._questions_needed(payload["districts"], payload["plan"]),
                         [1, 2, 2])
        for index, row in enumerate(payload["districts"]):
            session = f"r{160 + index}"
            state = workflow.ACTIONS["start-disambiguation"](
                self.db, {"session": session, "name": "three", "as_of": ASK["as_of"]})
            answered = 0
            while state["question"]:
                answered += 1
                landmark = state["question"]["landmark"]
                state = workflow.ACTIONS["answer-disambiguation"](
                    self.db, {"session": session, "name": "three", "as_of": ASK["as_of"],
                              "question": answered, "landmark": landmark,
                              "nearby": landmark in row["landmarks"]})
            self.assertEqual(state["resolved"]["source"], "single")
            self.assertEqual(state["resolved"]["district"], row["district"])

    def test_popular_district_needs_the_fewest_questions(self):
        workflow.ACTIONS["publish-district-group"](self.db, {
            "name": "uneven", "revision": 1,
            "districts": [
                {"district": "popular", "search_count": 90, "landmarks": ["metro"]},
                {"district": "rare", "search_count": 1, "landmarks": ["park"]},
                {"district": "niche", "search_count": 1, "landmarks": ["lake"]},
            ],
        })
        state = workflow.ACTIONS["start-disambiguation"](
            self.db, {"session": "r157", "name": "uneven", "as_of": ASK["as_of"]})
        self.assertEqual(state["question"], {"number": 1, "landmark": "metro"})
        state = workflow.ACTIONS["answer-disambiguation"](
            self.db, {"session": "r157", "name": "uneven", "as_of": ASK["as_of"],
                      "question": 1, "landmark": "metro", "nearby": True})
        self.assertEqual(state["resolved"]["district"], "popular")
        self.assertEqual(state["questions_answered"], 1)
