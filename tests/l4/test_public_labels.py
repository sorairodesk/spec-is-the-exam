"""影響予測の番号に添える公開用の文。鍵と台帳の title を学生に出さない。"""

import copy
import json

from n1.api.app import Config, make_app
from n1.api.deps import COOKIE_NAME, sign_session
from n1.api.testing import Client
from n1.change.public_labels import public_labels

from l4_helpers import MATERIALS, TempDirTest, add_attempt, seed_course

SECRET = b"k" * 32
LEDGER = json.loads((MATERIALS / "ledger" / "teacher-ledger.json").read_text(encoding="utf-8"))
IDS = LEDGER["option_universe"]
TITLES = [i["title"] for g in ("requirements", "acceptance_criteria") for i in LEDGER[g]]


class PublicLabelsTest(TempDirTest):
    def test_every_option_of_every_card_has_a_label(self):
        labels = public_labels(LEDGER, IDS)
        self.assertEqual(list(labels), IDS)
        self.assertEqual(len(labels), 14)
        self.assertEqual(labels["R1"], "Checking out a copy")
        self.assertEqual(labels["A8"], "Looking up a due date gives the date fixed at checkout")
        for card in LEDGER["cards"].values():  # どのカードでも同じ文
            self.assertEqual(public_labels(LEDGER, card["options_presented"]), labels)

    def test_changed_title_drops_only_that_label(self):
        other = copy.deepcopy(LEDGER)
        other["acceptance_criteria"][0]["title"] = "別の意味の項目"
        other["requirements"][1]["title"] = LEDGER["requirements"][2]["title"]
        labels = public_labels(other, IDS)
        self.assertEqual([i for i in IDS if i not in labels], ["R2", "A1"])

    def test_unknown_id_and_missing_item_have_no_label(self):
        self.assertEqual(public_labels(LEDGER, ["A99"]), {})
        self.assertEqual(public_labels({"requirements": [], "acceptance_criteria": []}, IDS), {})

    def test_student_responses_show_labels_without_ledger_titles_or_keys(self):
        app = make_app(Config(data_dir=self.tmp / "data", secret=SECRET))
        conn = app.ctx.connect()
        self.addCleanup(conn.close)
        seed_course(conn)
        add_attempt(conn, "a1", "s1")
        professor, student = Client(app), Client(app)
        professor.cookies[COOKIE_NAME] = sign_session(SECRET, "p1")
        student.cookies[COOKIE_NAME] = sign_session(SECRET, "s1")
        self.assertEqual(professor.post("/exam_versions/ev1/change_release", json_body={},
                                        headers={"X-Request-Id": "rel", "If-Match": "0"}).status, 201)

        response = student.get("/attempts/a1/change")
        self.assertEqual(response.json()["card"]["choice_labels"], public_labels(LEDGER, IDS))
        sent = json.dumps(response.json(), ensure_ascii=False)
        for hidden in ("change_keys", "keep_keys", *(t for t in TITLES if len(t) > 8)):
            self.assertNotIn(hidden, sent)

        page = student.get("/ui/attempts/a1/change")
        self.assertEqual(page.status, 200, page.text)
        form = page.text.split('<form id="prediction"')[1].split("</form>")[0]
        for cid, label in public_labels(LEDGER, IDS).items():
            cell = form.split(f'data-choice-id="{cid}"')[1].split("</td>")[0]
            self.assertIn(f"data-rule-public>{label}</span>", cell)
        for hidden in ("change_keys", "keep_keys", *TITLES):
            self.assertNotIn(hidden, form)
