import unittest
from unittest.mock import patch
from scripts import check_updates as monitor

STANDARD = {"code": "NFTC_103", "title": "스프링클러설비의 화재안전기술기준"}
A = {"행정규칙명": "간이스프링클러설비의 화재안전기술기준(NFTC 103A)",
     "행정규칙일련번호": "2100000250560", "행정규칙ID": "1"}
B = {"행정규칙명": "스프링클러설비의 화재안전기술기준（NFTC 103）",
     "행정규칙일련번호": "2100000275054", "행정규칙ID": "2",
     "발령번호": "2026-8", "발령일자": "20260227", "시행일자": "20260301"}
C = dict(B, 행정규칙일련번호="2100000275070", 발령번호="2026-9", 시행일자="20261201")

class MonitorTests(unittest.TestCase):
    def test_103_not_103a_in_either_order(self):
        for items in ([A, B], [B, A]):
            self.assertEqual(monitor.match_standard(items, STANDARD), (B, ""))
        self.assertIsNone(monitor.match_standard([A], STANDARD)[0])

    def test_conflicting_explicit_code_rejected(self):
        for wrong in ("NFTC 103A", "NFTC 103B", "NFPC 103", "NFTC 103 AND NFTC 103A"):
            item = dict(B, 행정규칙명=f"{STANDARD['title']} ({wrong})")
            self.assertIsNone(monitor.match_standard([item], STANDARD)[0])

    def test_exact_bare_title_works(self):
        row = dict(B, 행정규칙명=STANDARD["title"])
        self.assertEqual(monitor.match_standard([row], STANDARD), (row, ""))

    def test_versions_ranked_only_inside_same_rule_family(self):
        self.assertEqual(monitor.match_standard([C, B], STANDARD), (C, ""))
        for other in (dict(C, 행정규칙ID="3"),dict(C, 시행일자=B["시행일자"]),dict(C, 시행일자="")):
            self.assertIsNone(monitor.match_standard([B, other], STANDARD)[0])

    def test_public_link_does_not_copy_request_credentials(self):
        cur = monitor.build_snapshot(STANDARD, dict(B, 행정규칙상세링크="/DRF/lawService.do?OC=not-for-public"))
        self.assertTrue(cur["identityVerified"])
        self.assertEqual(cur["htmlUrl"], "https://www.law.go.kr/LSW/admRulInfoP.do?admRulSeq=2100000275054")
        self.assertEqual(cur["effectiveDate"], "2026.03.01")

    def test_metadata_not_hash_only(self):
        prev = monitor.build_snapshot(STANDARD, B)
        cur = monitor.build_snapshot(STANDARD, C)
        self.assertEqual(monitor.diff_changed(prev, cur)[0], "VERSION_CHANGE")
        self.assertEqual(monitor.diff_changed(prev, dict(prev, sourceHash="new")), ("REVIEW", ["sourceHash"]))
        self.assertEqual(monitor.diff_changed(prev, dict(prev, htmlUrl="new")), ("", []))
        self.assertEqual(monitor.diff_changed(dict(prev, identityVerified=False), cur), ("", []))
        self.assertEqual(monitor.build_snapshot(STANDARD, dict(B, id="4"))["sourceHash"], prev["sourceHash"])

    def test_unmatched_query_no_success(self):
        with patch.object(monitor.time, "sleep"), patch.object(monitor,"http_get_json",return_value={"AdmRulSearch":{"admrul":[A]}}):
            self.assertEqual(monitor.fetch_standard(STANDARD)["status"], "NOT_FOUND")
        with patch.object(monitor,"http_get_json",return_value={"error":"quota"}):
            self.assertEqual(monitor.fetch_standard(STANDARD)["status"], "ERROR")

    def test_exact_code_search_recovers_when_title_search_only_finds_neighbor(self):
        responses = [{"AdmRulSearch":{"admrul":[A]}}, {"AdmRulSearch":{"admrul":[B]}}]
        with patch.object(monitor.time, "sleep"), patch.object(monitor,"http_get_json",side_effect=responses) as api:
            self.assertEqual(monitor.fetch_standard(STANDARD)["seq"], B["행정규칙일련번호"])
        self.assertEqual(api.call_args.args[1]["query"], "NFTC 103")

    def test_failure_and_skipped_visible_with_verified_previous_version(self):
        verified = monitor.build_snapshot(STANDARD, B)
        failure = monitor.build_snapshot(STANDARD, None, "request failed")
        def fail(_):
            monitor.CONSECUTIVE_ERRORS = 5
            return failure
        with patch.object(monitor, "CONSECUTIVE_ERRORS", 0), \
             patch.object(monitor, "load_json", return_value={"items":[STANDARD,dict(STANDARD,code="NFTC_103A")]}), \
             patch.object(monitor, "fetch_standard", side_effect=fail), patch.object(monitor.time, "sleep"):
            latest, changes, checks, stats = monitor.process_scope("NFTC","unused",{"NFTC_103":verified})
        self.assertEqual(changes, [])
        self.assertEqual(stats["total"], 2)
        self.assertEqual((stats["error"],stats["skipped"]), (1,1))
        self.assertEqual([c["status"] for c in checks], ["ERROR","SKIPPED"])
        self.assertEqual(latest["NFTC_103"]["lastVerified"]["seq"], verified["seq"])
        self.assertEqual(latest["NFTC_103"]["htmlUrl"], "")

if __name__ == "__main__":
    unittest.main()
