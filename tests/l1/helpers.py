import tempfile
import unittest
from pathlib import Path

from n1.core import db

# このリポジトリ（デモの教材を固定 commit から読む。n1.api.demo）
REPO = Path(__file__).resolve().parents[2]


class TempDirTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)


def seed(conn, *, attempt_id="a1", state="DRAFT"):
    """教授 p1、学生 s1・s2、コース c1、承認済みでない ExamVersion ev1、Attempt を作る。"""
    conn.execute("INSERT INTO users(user_id, display_name, role, auth_kind) VALUES ('p1','教授','professor','demo')")
    conn.execute("INSERT INTO users(user_id, display_name, role, auth_kind) VALUES ('s1','学生1','student','demo')")
    conn.execute("INSERT INTO users(user_id, display_name, role, auth_kind) VALUES ('s2','学生2','student','demo')")
    conn.execute("INSERT INTO courses(course_id, title, class_size_frozen) VALUES ('c1','C',2)")
    conn.execute("INSERT INTO enrollments(course_id, user_id, role) VALUES ('c1','p1','professor')")
    conn.execute("INSERT INTO enrollments(course_id, user_id, role) VALUES ('c1','s1','student')")
    conn.execute("INSERT INTO enrollments(course_id, user_id, role) VALUES ('c1','s2','student')")
    conn.execute(
        "INSERT INTO exam_versions(exam_version_id, course_id, manifest_schema, manifest_sha256, manifest_json, selected_card)"
        " VALUES ('ev1','c1','n1.manifest/v1','x','{}','C2')"
    )
    conn.execute(
        "INSERT INTO attempts(attempt_id, course_id, exam_version_id, student_id, state, revision) VALUES (?,?,?,?,?,0)",
        (attempt_id, "c1", "ev1", "s1", state),
    )
