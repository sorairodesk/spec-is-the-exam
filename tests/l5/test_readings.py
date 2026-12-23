"""教授の閲覧・読了・分数の記録と、D2・D3（interfaces §9.16、設計 §6.2）。"""

import datetime

from n1.contracts import Forbidden, IdempotencyConflict, InvalidRequest, StateConflict
from n1.grading import grade, m9, machine, readings

from test_m8_m9 import M9Base, now_jst


def add_professor(conn, user_id="p2", course_id="c1"):
    conn.execute("INSERT INTO users(user_id, display_name, role, auth_kind) VALUES (?,?,'professor','demo')",
                 (user_id, user_id))
    conn.execute("INSERT INTO enrollments(course_id, user_id, role) VALUES (?,?,'professor')", (course_id, user_id))


class ReadingsBase(M9Base):
    def classify(self):
        """a1 は sample_pool、a2 は excluded（M9 のバッチ）。"""
        self.fill("a1")
        self.ready_of("a1")
        self.batch(now_jst())

    def rec(self, kind, minutes=None, *, aid="a1", actor="p1", rid=None):
        return readings.record_reading(self.conn, aid, kind=kind, minutes=minutes, actor_id=actor,
                                       request_id=rid or self.rid())

    def count(self, table):
        return self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

    def frozen_facts(self):
        """記録の前後で変わってはいけない値。"""
        row = self.conn.execute("SELECT state, revision FROM attempts WHERE attempt_id='a1'").fetchone()
        return {
            "attempt": (row["state"], row["revision"]),
            "grades": [tuple(r) for r in self.conn.execute("SELECT * FROM grades ORDER BY grade_id")],
            "m8": [tuple(r) for r in self.conn.execute("SELECT * FROM m8_results ORDER BY rowid")],
            "m9": [tuple(r) for r in self.conn.execute("SELECT * FROM m9_classifications ORDER BY rowid")],
            "batches": [tuple(r) for r in self.conn.execute("SELECT * FROM m9_batches ORDER BY rowid")],
            "seeds": self.count("m9_seeds"),
        }


class ViewTest(ReadingsBase):
    def test_only_first_view_is_recorded(self):
        first = readings.record_view(self.conn, "a1", professor_id="p1")
        again = readings.record_view(self.conn, "a1", professor_id="p1")
        self.assertEqual(first, again)
        self.assertEqual(self.count("professor_views"), 1)

    def test_two_professors_count_as_one_unique_view(self):
        add_professor(self.conn)
        readings.record_view(self.conn, "a1", professor_id="p1")
        readings.record_view(self.conn, "a1", professor_id="p2")
        self.assertEqual(self.count("professor_views"), 2)
        self.assertEqual(readings.reading_summary(self.conn, "ev1")["unique_viewed"], 1)
        self.assertEqual(len(readings.reading_state(self.conn, "a1")["views"]), 2)

    def test_student_and_other_course_professor_are_refused(self):
        for who in ("s1", "p9"):
            with self.assertRaises(Forbidden):
                readings.record_view(self.conn, "a1", professor_id=who)
        self.assertEqual(self.count("professor_views"), 0)


class RecordTest(ReadingsBase):
    def test_read_is_refused_before_classification(self):
        with self.assertRaises(StateConflict):
            self.rec("read")
        self.assertEqual(self.count("professor_readings"), 0)

    def test_read_is_refused_for_excluded(self):
        self.classify()
        self.assertEqual(m9.classification(self.conn, "a2")["category"], "excluded")
        with self.assertRaises(StateConflict):
            self.rec("read", aid="a2")

    def test_read_once_per_professor_and_replay(self):
        self.classify()
        first = self.rec("read", rid="r-1")
        self.assertFalse(first["replayed"])
        replay = self.rec("read", rid="r-1")
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["reading_id"], first["reading_id"])
        self.rec("read", rid="r-2")          # 別の要求でも、同じ教授の read は増えない
        self.assertEqual(self.count("professor_readings"), 1)
        self.assertEqual(readings.reading_summary(self.conn, "ev1")["read"], 1)

    def test_two_professors_read_counts_attempt_once(self):
        self.classify()
        add_professor(self.conn)
        self.rec("read")
        self.rec("read", actor="p2")
        self.assertEqual(self.count("professor_readings"), 2)
        self.assertEqual(readings.reading_state(self.conn, "a1")["read_by"], ["p1", "p2"])
        self.assertEqual(readings.reading_summary(self.conn, "ev1")["read"], 1)

    def test_same_request_id_with_other_body_is_409(self):
        self.rec("prep", 30, rid="r-1")
        with self.assertRaises(IdempotencyConflict):
            self.rec("prep", 31, rid="r-1")
        with self.assertRaises(IdempotencyConflict):
            self.rec("oral", 30, rid="r-1")
        self.assertEqual(self.count("professor_readings"), 1)

    def test_student_and_other_course_professor_are_refused(self):
        for who in ("s1", "p9"):
            with self.assertRaises(Forbidden):
                self.rec("prep", 5, actor=who)
        self.assertEqual(self.count("professor_readings"), 0)

    def test_bad_input_is_refused(self):
        for kind, minutes in (("other", 1), ("prep", None), ("prep", -1), ("prep", 601), ("prep", True),
                              ("oral", "5"), ("read", 5)):
            with self.assertRaises(InvalidRequest, msg=(kind, minutes)):
                self.rec(kind, minutes)
        with self.assertRaises(InvalidRequest):
            readings.record_reading(self.conn, "a1", kind="prep", minutes=1, actor_id="p1", request_id="")
        self.assertEqual(self.count("professor_readings"), 0)

    def test_latest_minutes_per_professor_and_kind_is_used(self):
        self.rec("prep", 30)
        self.rec("prep", 45)
        self.rec("oral", 10)
        add_professor(self.conn)
        self.rec("prep", 15, actor="p2")
        state = readings.reading_state(self.conn, "a1")
        self.assertEqual(state["prep_minutes"], {"p1": 45, "p2": 15})
        self.assertEqual(state["oral_minutes"], {"p1": 10})
        summary = readings.reading_summary(self.conn, "ev1")
        self.assertEqual((summary["prep_minutes_total"], summary["prep_attempts"]), (60, 1))
        self.assertEqual((summary["oral_minutes_total"], summary["oral_attempts"]), (10, 1))


class SummaryTest(ReadingsBase):
    def test_counts_by_category(self):
        empty = readings.reading_summary(self.conn, "ev1")
        self.assertEqual((empty["attempts"], empty["unclassified"], empty["read"]), (2, 2, 0))
        self.classify()
        summary = readings.reading_summary(self.conn, "ev1")
        self.assertEqual((summary["attempts"], summary["flag"], summary["sample_pool"], summary["sample_selected"],
                          summary["excluded"], summary["unclassified"]), (2, 0, 1, 1, 1, 0))


class NoEffectTest(ReadingsBase):
    def test_recording_changes_nothing_else_and_final_needs_no_read(self):
        self.classify()
        before = self.frozen_facts()
        readings.record_view(self.conn, "a1", professor_id="p1")
        self.rec("read")
        self.rec("prep", 20)
        self.rec("oral", 12)
        self.assertEqual(self.frozen_facts(), before)

    def test_final_works_without_any_read(self):
        self.classify()
        resp, _ = self.final_of("a1")
        self.assertEqual(resp["attempt"]["state"], "FINAL")
        self.assertEqual(self.count("professor_readings"), 0)

    def test_recording_after_final_works_and_keeps_the_grade(self):
        self.classify()
        self.final_of("a1")
        before = self.frozen_facts()
        readings.record_view(self.conn, "a1", professor_id="p1")
        self.rec("read")
        self.rec("prep", 5)
        self.assertEqual(self.frozen_facts(), before)
        self.assertEqual(before["attempt"][0], "FINAL")


class TimingTest(ReadingsBase):
    def release_row(self):
        return self.conn.execute("SELECT change_release_id, released_at_utc FROM change_releases").fetchone()

    def add_view(self, aid, seconds_after_release):
        rel = self.release_row()
        at = datetime.datetime.fromisoformat(rel["released_at_utc"].replace("Z", "+00:00")) + datetime.timedelta(
            seconds=seconds_after_release)
        stamp = at.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
        self.conn.execute("INSERT INTO change_views(attempt_id, change_release_id, first_viewed_at_utc) VALUES (?,?,?)",
                          (aid, rel["change_release_id"], stamp))
        return at

    def add_p2(self, aid, at):
        self.conn.execute(
            "INSERT INTO snapshots(snapshot_id, attempt_id, phase, spec_sha, code_sha, student_test_sha, parent_snapshot_id,"
            " git_ref, created_at_utc) VALUES (?,?,'P2','a','b','c',?,?,?)",
            (f"snap-{aid}-p2", aid, f"snap-{aid}-p1", "2" * 40, at.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"))

    def test_two_gaps_are_separate_values(self):
        viewed = self.add_view("a2", 3600)
        self.add_p2("a2", viewed + datetime.timedelta(seconds=7200))
        timing = readings.timing_view(self.conn, "a2")
        self.assertEqual(timing["release_to_first_view_seconds"], 3600)
        self.assertEqual(timing["first_view_to_revision_seconds"], 7200)
        self.assertFalse(timing["extended"])

    def test_missing_data_is_none(self):
        timing = readings.timing_view(self.conn, "a2")      # 閲覧も P2 もない
        self.assertIsNone(timing["release_to_first_view_seconds"])
        self.assertIsNone(timing["first_view_to_revision_seconds"])
        viewed = self.add_view("a2", 60)
        self.assertEqual(readings.timing_view(self.conn, "a2")["release_to_first_view_seconds"], 60)
        self.assertIsNone(readings.timing_view(self.conn, "a2")["first_view_to_revision_seconds"])
        self.add_p2("a2", viewed - datetime.timedelta(seconds=5))     # 負の差は出さない
        self.assertIsNone(readings.timing_view(self.conn, "a2")["first_view_to_revision_seconds"])

    def test_extension_mark_by_accommodation_or_later_deadline(self):
        # attempts は state と revision しか更新できないので、別の試験版を作らず、行を足して確かめる
        def add(aid, student, *, deadline=None, accommodation=None):
            self.conn.execute("INSERT INTO users(user_id, display_name, role, auth_kind) VALUES (?,?,'student','demo')",
                              (student, student))
            self.conn.execute("INSERT INTO enrollments(course_id, user_id, role) VALUES ('c1',?,'student')", (student,))
            self.conn.execute(
                "INSERT INTO attempts(attempt_id, course_id, exam_version_id, student_id, state, revision, deadline_utc,"
                " accommodation_json) VALUES (?,?,?,?,?,?,?,?)",
                (aid, "c1", "ev1", student, "FROZEN", 2, deadline, accommodation))

        add("x1", "sx1", deadline="2026-12-25T00:00:00Z")
        add("x2", "sx2", deadline="2026-12-25T00:00:00Z")
        add("x3", "sx3", deadline="2026-12-26T00:00:00Z")
        add("x4", "sx4", deadline="2026-12-25T00:00:00Z", accommodation='{"extra_minutes": 30}')
        add("x5", "sx5", accommodation="{}")
        self.assertFalse(readings.timing_view(self.conn, "x1")["extended"])
        self.assertFalse(readings.timing_view(self.conn, "x2")["extended"])
        self.assertTrue(readings.timing_view(self.conn, "x3")["extended"])          # 締切が最も早いものより後
        timing = readings.timing_view(self.conn, "x4")
        self.assertTrue(timing["extended"])                                          # 配慮の記録がある
        self.assertNotIn("extra_minutes", repr(timing))                              # 配慮の中身は返さない
        self.assertFalse(readings.timing_view(self.conn, "x5")["extended"])          # 空の配慮は延長ではない


class DisruptedTest(ReadingsBase):
    def add_run(self, aid, purpose, phase, status):
        self.conn.execute(
            "INSERT INTO runs(run_id, exam_version_id, attempt_id, purpose, phase, status, result_json, created_at_utc)"
            " VALUES (?,'ev1',?,?,?,?,'{}','2026-12-23T00:00:00Z')", (self.rid(), aid, purpose, phase, status))

    def disrupted(self, aid="a1"):
        return readings.timing_view(self.conn, aid)["disrupted"]

    def test_only_infra_error_runs_of_this_attempt_count(self):
        self.add_run("a1", "p1_contract", "P1", "ok")
        self.add_run("a2", "p1_contract", "P1", "infra_error")
        self.assertFalse(self.disrupted("a1"))
        self.assertTrue(self.disrupted("a2"))

    def test_diagnostic_p1_side_run_does_not_count(self):
        self.add_run("a1", "p2_contract", "P1", "infra_error")
        self.assertFalse(self.disrupted())
        self.add_run("a1", "p2_contract", "P2", "infra_error")
        self.assertTrue(self.disrupted())

    def test_extension_and_disruption_are_separate(self):
        self.add_run("a1", "mutation", None, "infra_error")
        timing = readings.timing_view(self.conn, "a1")
        self.assertEqual((timing["extended"], timing["disrupted"]), (False, True))


class D3Test(ReadingsBase):
    def test_value_and_na(self):
        self.assertEqual(machine.d3_value({"p2p": {"kept": 8, "new_regression": 2, "undetermined": 0}}),
                         {"numerator": 8, "denominator": 10})
        self.assertIsNone(machine.d3_value({"p2p": {"kept": 0, "new_regression": 0, "fixed_existing": 3}}))   # 分母 0
        self.assertIsNone(machine.d3_value({"p2p": {"kept": 5, "new_regression": 0, "undetermined": 1}}))     # Run が揃わない
        self.assertIsNone(machine.d3_value({}))
        self.assertIsNone(machine.d3_value(None))

    def test_numerator_never_exceeds_denominator(self):
        got = machine.d3_value({"p2p": {"kept": 3, "new_regression": 4, "inherited_defect": 9}})
        self.assertEqual((got["numerator"], got["denominator"]), (3, 7))
