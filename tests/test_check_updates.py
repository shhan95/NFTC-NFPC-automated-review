import unittest
import json
from pathlib import Path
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

    def test_old_version_not_new_amendment_and_high_water_mark_preserved(self):
        old = monitor.build_snapshot(STANDARD, B)
        new = monitor.build_snapshot(STANDARD, C)
        self.assertEqual(monitor.diff_changed(new,old)[0],"ROLLBACK")
        with patch.object(monitor,"batch_catalog",return_value=[]), patch.object(monitor,"discover_standards",return_value=([STANDARD],[])), patch.object(monitor,"collect_scope",return_value={STANDARD["code"]:old}), patch.object(monitor,"load_json",return_value={"items":[STANDARD]}):
            latest,changes,checks,stats=monitor.process_scope("NFTC","unused",{STANDARD["code"]:new})
        self.assertEqual(changes,[])
        self.assertTrue(checks[0]["versionConflict"])
        self.assertEqual(stats["review"],1)
        self.assertEqual(monitor.last_verified(latest[STANDARD["code"]])["seq"],new["seq"])
        self.assertEqual(monitor.diff_changed(latest[STANDARD["code"]],new)[0],"")

    def test_public_reason_checks_exact_version_metadata_and_contents(self):
        change={"code":"NFPC_607","title":"전기저장시설의 화재안전성능기준","noticeNo":"2026-36","effectiveDate":"2026.12.24","seq":"2100000290710"}
        source="<h1>전기저장시설의 화재안전성능기준(NFPC 607)</h1><p>[시행 2026. 12. 24.] [소방청고시 제2026-36호]</p><h2>제정·개정이유</h2><p>◇ 제 · 개정 이유</p><p>무정전전원공급장치가 추가되어 관련 시설 기준을 명확하게 규정하고자 함.</p><p>◇ 주요내용</p><p>전기저장시설 분류 조정(제2조)</p>"
        result=monitor.parse_revision_reason(source,change)
        self.assertIn("무정전전원공급장치",result)
        self.assertIn("주요내용",result)
        for wrong in [source.replace("2026-36","2026-25"),source.replace("NFPC 607","NFPC 607A"),source.replace("12. 24.","05. 04."),source.split("◇")[0]]:
            self.assertEqual(monitor.parse_revision_reason(wrong,change),"")
        self.assertIn("urlMode=admRulRvsInfoR",monitor.revision_reason_url(change["seq"]))

    def test_alternate_api_detail_envelope_without_trusting_error_response(self):
        payload={"admRul":{"행정규칙기본정보":{"행정규칙일련번호":B["행정규칙일련번호"],"행정규칙명":B["행정규칙명"]},"조문내용":"1. 기준 10m","제개정이유내용":"개정 사유"}}
        with patch.object(monitor,"http_get_json",return_value=payload):
            result=monitor.fetch_version_detail(B["행정규칙일련번호"],STANDARD)
        self.assertEqual(result["body"],["1. 기준 10m"])
        self.assertEqual(result["reason"],"개정 사유")
        with patch.object(monitor,"http_get_json",return_value={"result":"사용자 검증 실패"}):
            self.assertIsNone(monitor.fetch_version_detail(B["행정규칙일련번호"],STANDARD))
    
    def test_deduplicate_run361_whole_blocks(self):
        fixture=json.loads((Path(__file__).parent/"run361.json").read_text(encoding="utf8"))
        for event in fixture["record"]["detailUpdates"]:
            raw=event["officialReason"]
            once=monitor.deduplicate_reason(raw)
            self.assertEqual(raw,once+"\n"+once)
            self.assertEqual(once.count("◇ 제ㆍ개정 이유"),1)
            self.assertEqual(once.count("◇ 주요내용"),1)
        self.assertEqual(monitor.deduplicate_reason("a\nb\na\nc"),"a\nb\na\nc")
        
    def test_daily_confirmed_and_no_realert_against_previous_day(self):
        fixture=json.loads((Path(__file__).parent/"run361.json").read_text(encoding="utf8"))
        latest=fixture["record"]
        day=latest["date"]
        data={"records":[latest,{"date":"2026-12-29","changes":[]}]}
        daily,new,prior=monitor.daily_amendments(data,[],day)
        self.assertEqual(len(daily),3)
        self.assertEqual(new,[])
        self.assertEqual(data["notificationOutbox"],{})
        self.assertEqual(prior,"2026-12-29")
        tomorrow="2026-12-31"
        daily,new,prior=monitor.daily_amendments(data,latest["detailUpdates"],tomorrow)
        self.assertEqual((len(daily),len(new),prior),(0,0,day))
        candidate=next(iter(fixture["pendingDetails"].values()))
        self.assertFalse(monitor.confirmed_amendment(candidate))
        self.assertFalse(monitor.confirmed_amendment(latest["checks"][0]))
        confirmed={**candidate,"reasonStatus":"CONFIRMED","reasonSource":"OFFICIAL_API",
                   "officialReason":"공식 제·개정이유","detailStatus":"COMPARED"}
        daily,new,prior=monitor.daily_amendments(data,[confirmed],tomorrow)
        self.assertEqual(len(daily),1)
        self.assertEqual(len(new),1)
        self.assertEqual(len(data["notificationOutbox"]),1)
        data["records"].insert(0,{"date":tomorrow,"changes":[confirmed]})
        daily,new,_=monitor.daily_amendments(data,[confirmed],tomorrow)
        self.assertEqual(len(daily),1)
        self.assertEqual(new,[])
        # Rechecks retain today's cumulative event, not repeat alert.
        with patch.object(monitor,"post_webhook",return_value=False):
            self.assertFalse(monitor.notify_saved(data))
            self.assertEqual(len(data["notificationOutbox"]),1)
        with patch.object(monitor,"post_webhook",return_value=True) as post, patch.object(monitor,"save_json"):
            self.assertTrue(monitor.notify_saved(data))
            self.assertEqual(len(post.call_args.args[1]),1)
            self.assertEqual(data["notificationOutbox"],{})
        with patch.object(monitor,"ALERT_WEBHOOK_URL",""),patch.object(monitor.urllib.request,"urlopen") as post:
            self.assertTrue(monitor.post_webhook(latest,[]))
            post.assert_not_called()

    def test_unconfirmed_reason_metadata_and_no_previous_version_not_amendments(self):
        fixture=json.loads((Path(__file__).parent/"run361.json").read_text(encoding="utf8"))
        e=fixture["record"]["detailUpdates"][0]
        self.assertTrue(monitor.confirmed_amendment(e))
        for update in [{"reasonStatus":"PENDING"},{"reasonSource":"USER_SCREENSHOT"},{"detailStatus":"PENDING"},
                       {"revisionType":"제정"},{"versionConflict":True},{"previousSeq":e["seq"]},{"noticeNo":""}]:
            self.assertFalse(monitor.confirmed_amendment({**e,**update}))

    def test_reason_survives_missing_old_body(self):
        ch={"code":STANDARD["code"],"title":STANDARD["title"],"previousSeq":"1","seq":"2"}
        with patch.object(monitor,"fetch_version_detail",side_effect=[None,{"body":[],"reason":"공식 제·개정이유"}]), patch.object(monitor,"fetch_revision_reason") as fallback:
            result=monitor.enrich_change(ch)
        self.assertEqual(result["detailStatus"],"PENDING")
        self.assertEqual(result["reasonStatus"],"CONFIRMED")
        self.assertEqual(result["officialReason"],"공식 제·개정이유")
        fallback.assert_not_called()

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
        # A historical baseline must not be treated as today's successful lookup
        # when scheduled recovery enables LAWGO_RESUME_DAY.
        verified["checkedAt"] = "2000-01-01T08:00:00+09:00"
        failure = monitor.build_snapshot(STANDARD, None, "request failed")
        def fail(_):
            monitor.CONSECUTIVE_ERRORS = 5
            return failure
        with patch.object(monitor, "CONSECUTIVE_ERRORS", 0), \
             patch.object(monitor, "MAX_ROUNDS", 1), patch.object(monitor,"batch_catalog",return_value=[]), \
             patch.object(monitor, "load_json", return_value={"items":[STANDARD,dict(STANDARD,code="NFTC_103A")]}), \
             patch.object(monitor, "fetch_standard", side_effect=fail), patch.object(monitor.time, "sleep"):
            latest, changes, checks, stats = monitor.process_scope("NFTC","unused",{"NFTC_103":verified})
        self.assertEqual(changes, [])
        self.assertEqual(stats["total"], 2)
        self.assertEqual((stats["error"],stats["skipped"]), (1,1))
        self.assertEqual([c["status"] for c in checks], ["ERROR","SKIPPED"])
        self.assertEqual(latest["NFTC_103"]["lastVerified"]["seq"], verified["seq"])
        self.assertEqual(latest["NFTC_103"]["htmlUrl"], "")

    def test_batch_exact_id_and_missing_retry_only(self):
        one = dict(STANDARD)
        two = {"code":"NFTC_103A","title":"간이스프링클러설비의 화재안전기술기준"}
        failure = monitor.build_snapshot(two,None,"timeout")
        success = monitor.build_snapshot(two,A)
        with patch.object(monitor,"MAX_ROUNDS",3), patch.object(monitor.time,"sleep"), \
             patch.object(monitor,"fetch_standard",side_effect=[failure,success]) as lookup:
            result = monitor.collect_scope("NFTC",[one,two],[B])
        self.assertEqual(result[one["code"]]["status"],"FOUND")
        self.assertEqual(result[two["code"]]["status"],"FOUND")
        self.assertEqual([x.args[0]["code"] for x in lookup.call_args_list],[two["code"],two["code"]])

    def test_batch_requires_complete_catalog_and_explicit_code(self):
        bare = dict(B,행정규칙명=STANDARD["title"])
        with patch.object(monitor,"http_get_json",return_value={"AdmRulSearch":{"totalCnt":"3","admrul":[B,A]}}):
            self.assertEqual(monitor.batch_catalog("NFTC"),[])
        with patch.object(monitor,"http_get_json",return_value={"AdmRulSearch":{"totalCnt":"2","admrul":[B,bare]}}):
            self.assertEqual(monitor.batch_catalog("NFTC"),[B])

    def test_new_standard_needs_second_exact_authoritative_lookup(self):
        item = {"행정규칙명":"테스트설비의 화재안전기술기준(NFTC 999)","행정규칙일련번호":"2100000999999",
                "소관부처명":"국립소방연구원","발령번호":"2026-99","시행일자":"20261231"}
        with patch.object(monitor,"http_get_json",return_value={"AdmRulSearch":{"admrul":[item]}}):
            all_items,added = monitor.discover_standards("NFTC",[STANDARD],[item])
        self.assertEqual([x["code"] for x in added],["NFTC_999"])
        self.assertEqual(len(all_items),2)
        with patch.object(monitor,"http_get_json",return_value={"AdmRulSearch":{"admrul":[dict(item,행정규칙일련번호="2")]}}):
            self.assertEqual(monitor.discover_standards("NFTC",[STANDARD],[item])[1],[])
        with patch.object(monitor,"http_get_json") as api:
            self.assertEqual(monitor.discover_standards("NFTC",[STANDARD],[dict(item,소관부처명="기타")])[1],[])
            api.assert_not_called()

    def test_detail_identity_and_actual_diff(self):
        def detail(row,content):
            return {"AdmRul":{"행정규칙기본정보":{"행정규칙일련번호":row["행정규칙일련번호"],"행정규칙명":row["행정규칙명"]},"조문내용":content}}
        ch={"code":STANDARD["code"],"title":STANDARD["title"],"previousSeq":B["행정규칙일련번호"],"seq":C["행정규칙일련번호"]}
        with patch.object(monitor,"http_get_json",side_effect=[detail(B,"1. 기준 10m"),detail(C,"1. 기준 15m")]):
            actual=monitor.enrich_change(dict(ch))
        self.assertEqual(actual["detailStatus"],"COMPARED")
        self.assertEqual(actual["detail"][0]["before"],"1. 기준 10m")
        self.assertEqual(actual["detail"][0]["after"],"1. 기준 15m")
        with patch.object(monitor,"http_get_json",side_effect=[detail(A,"1. 기준 10m"),detail(C,"1. 기준 15m")]):
            self.assertEqual(monitor.enrich_change(dict(ch))["detailStatus"],"PENDING")

    def test_batch_backoff_no_duplicate_on_success(self):
        with patch.object(monitor,"MAX_ROUNDS",3), patch.object(monitor,"fetch_standard") as api:
            result=monitor.collect_scope("NFTC",[STANDARD],[B])
        self.assertEqual(result["NFTC_103"]["status"],"FOUND")
        api.assert_not_called()

    def test_resume_only_todays_verified_data_for_scheduled_recovery(self):
        previous=monitor.build_snapshot(STANDARD,B)
        previous["checkedAt"]=monitor.TODAY+"T08:00:00+09:00"
        with patch.dict(monitor.os.environ,{"LAWGO_RESUME_DAY":"1"}), patch.object(monitor,"fetch_standard") as api:
            result=monitor.collect_scope("NFTC",[STANDARD],[],{STANDARD["code"]:previous})
        api.assert_not_called()
        self.assertTrue(result[STANDARD["code"]]["reusedToday"])
        self.assertEqual(result[STANDARD["code"]]["checkedAt"],previous["checkedAt"])
        for mode,stamp in [("0",previous["checkedAt"]),("1","2000-01-01T08:00:00+09:00")]:
            row=dict(previous,checkedAt=stamp)
            with patch.dict(monitor.os.environ,{"LAWGO_RESUME_DAY":mode}), patch.object(monitor,"fetch_standard",return_value=previous) as api:
                monitor.collect_scope("NFTC",[STANDARD],[],{STANDARD["code"]:row})
            api.assert_called_once()

    def test_official_505_hint_requires_exact_code_notice_date_and_body(self):
        std={"code":"NFTC_505","title":"무선통신보조설비의 화재안전기술기준"}
        hint=monitor.OFFICIAL_VERSION_HINTS[std["code"]]
        old=monitor.build_snapshot(std,{"행정규칙명":std["title"],"행정규칙일련번호":"2100000216276",
                "발령번호":"2022-239","발령일자":"20221201","시행일자":"20221201","제개정구분명":"제정"})
        header={"행정규칙명":std["title"]+" (NFTC 505)","행정규칙일련번호":hint["seq"],
                "발령번호":"제2026-68호","발령일자":"20261224","시행일자":"20261224","제개정구분명":"일부개정"}
        def official(h=header,body="2.2.1.3 변경 내용"):
            return {"admRul":{"행정규칙기본정보":h,"조문내용":body,"제개정이유내용":"공식 개정 이유"}}
        with patch.object(monitor,"http_get_json",return_value=official()):
            row=monitor.recover_official_version(std,old)
        self.assertEqual(row["seq"],hint["seq"])
        self.assertTrue(row["officialVersionHintVerified"])
        self.assertEqual(row["catalogSeq"],old["seq"])
        for bad in (dict(header,발령번호="2026-69"),dict(header,시행일자="20261225"),
                    dict(header,행정규칙명=std["title"]),dict(header,행정규칙일련번호=hint["aliases"][0])):
            with patch.object(monitor,"http_get_json",return_value=official(bad)):
                self.assertEqual(monitor.recover_official_version(std,old),old)
        with patch.object(monitor,"http_get_json",return_value=official(body="")):
            self.assertEqual(monitor.recover_official_version(std,old),old)
        later=dict(old,seq="2100000291999",announceDate="2026.12.30",effectiveDate="2026.12.30")
        with patch.object(monitor,"http_get_json") as lookup:
            self.assertEqual(monitor.recover_official_version(std,later),later)
            lookup.assert_not_called()

    def test_505_alias_keeps_previous_body_and_alerts_once_only_after_verified(self):
        hint=monitor.OFFICIAL_VERSION_HINTS["NFTC_505"]
        code="NFTC_505"; title="무선통신보조설비의 화재안전기술기준"
        key=f"{code}:{hint['aliases'][0]}"
        target=f"{code}:{hint['seq']}"
        pending={key:{"code":code,"scope":"NFTC","title":title,"status":"FOUND","kind":"VERSION_CHANGE",
                       "seq":hint["aliases"][0],"previousSeq":"2100000216276","detailStatus":"PENDING","reasonStatus":"PENDING",
                       **{f:hint[f] for f in ("noticeNo","announceDate","effectiveDate","revisionType")}}}
        previous=dict(pending[key],identityVerified=True)
        row=dict(previous,seq=hint["seq"],officialVersionHintVerified=True)
        self.assertEqual(monitor.diff_changed(previous,row),("",[]))
        monitor.reconcile_official_pending(pending,{code:dict(row,noticeNo="2026-99")})
        self.assertIn(key,pending)
        monitor.reconcile_official_pending(pending,{code:row})
        self.assertNotIn(key,pending)
        event=pending[target]
        self.assertEqual(event["previousSeq"],"2100000216276")
        self.assertEqual(event["priorCandidateSeq"],hint["aliases"][0])
        data={"records":[{"date":"2026-12-29","changes":[previous]}]}
        self.assertEqual(monitor.daily_amendments(data,[event],"2026-12-31")[1],[])
        event.update(reasonStatus="CONFIRMED",reasonSource="OFFICIAL_API",officialReason="공식 이유",detailStatus="COMPARED")
        daily,new,_=monitor.daily_amendments(data,[event],"2026-12-31")
        self.assertEqual(len(new),1)
        self.assertEqual(new[0]["detectedDate"],"2026-12-29")
        self.assertEqual(new[0]["confirmedDate"],"2026-12-31")
        self.assertEqual(monitor.daily_amendments(data,[event],"2026-12-31")[1],[])
        self.assertEqual(monitor.daily_amendments(data,[event],"2027-01-01")[1],[])

    def test_main_retains_same_day_history_and_pending_detail(self):
        import tempfile, os, json
        from pathlib import Path
        one=monitor.build_snapshot(STANDARD,B)
        two=monitor.build_snapshot(STANDARD,C)
        change={"code":STANDARD["code"],"scope":"NFTC","title":STANDARD["title"],"kind":"VERSION_CHANGE","status":"FOUND",
                "revisionType":"일부개정","seq":two["seq"],"previousSeq":one["seq"],"detailStatus":"PENDING"}
        st={"total":1,"found":1,"notFound":0,"error":0,"skipped":0,"changed":1,"review":0,"reusedToday":0}
        empty={k:0 for k in st}
        cwd=os.getcwd()
        with tempfile.TemporaryDirectory() as tmp:
            try:
                os.chdir(tmp)
                Path("data.json").write_text(json.dumps({"records":[{"date":monitor.TODAY,"summary":"earlier event","changes":[{"code":"PREVIOUS"}]}]}))
                with patch.object(monitor,"LAWGO_OC","fake"), patch.dict(monitor.os.environ,{"LAWGO_DEFER_NOTIFICATION":"1"}), \
                     patch.object(monitor,"process_scope",side_effect=[({},[],[],empty),({STANDARD["code"]:two},[change],[],st)]), \
                     patch.object(monitor,"enrich_change",side_effect=lambda row:row):
                    monitor.main()
                data=json.loads(Path("data.json").read_text())
                self.assertEqual(len(data["records"]),2)
                self.assertEqual(data["records"][1]["changes"][0]["code"],"PREVIOUS")
                self.assertEqual(len(data["pendingDetails"]),1)
            finally:
                os.chdir(cwd)

if __name__ == "__main__":
    unittest.main()

