const {readFileSync} = require("node:fs");
const assert = require("node:assert/strict");
const {test} = require("node:test");
const M = require("../monitor-model.js");
const read=file=>JSON.parse(readFileSync(file,"utf8"));
const data=read("data.json"), rows=M.build(read("standards_nfpc.json").items,read("standards_nftc.json").items,read("snapshot.json"),data.records[0]);
const defs=[{code:"NFTC_103",title:"스프링클러설비"},{code:"NFTC_103A",title:"간이스프링클러설비"}];
const found={status:"FOUND",identityVerified:true,seq:"2100000281674",effectiveDate:"2026.07.01"};
test("existing dataset retains all watchlist items; queries accept spaces and separators",()=>{
  assert.equal(rows.length,82);
  assert.equal(M.filter(rows,"nftc","all","NFTC 103A").length,1);
  assert.equal(M.filter(rows,"all","all","nftc_103a").length,1);
  assert.equal(M.filter(rows,"nfpc","all","NFTC 103A").length,0);
});
test("duplicate official version never gets a verified status",()=>{
  const xs=M.build([],defs,{nftc:{NFTC_103:found,NFTC_103A:found}},{checks:[]});
  assert.deepEqual(xs.map(x=>x.status),["NOT_FOUND","NOT_FOUND"]);
  assert.equal(xs[0].source,"");
  assert.match(xs[0].reference,/2100000281674/);
});
test("failed result never presents a saved source as current",()=>{
  const [x]=M.build([],defs,{nftc:{NFTC_103:{status:"ERROR",lastVerified:found}}},null);
  assert.equal(x.status,"ERROR");assert.ok(x.prior);assert.equal(x.source,"");
});
test("source links reject other hosts, credentials and non-permalink paths",()=>{
  assert.equal(M.official("https://example.org/LSW/admRulInfoP.do?admRulSeq=2100000281674"),"");
  assert.equal(M.official("https://abc@www.law.go.kr/LSW/admRulInfoP.do?admRulSeq=2100000281674"),"");
  assert.equal(M.official("https://www.law.go.kr/wrong?admRulSeq=2100000281674"),"");
  assert.match(M.official(undefined,found.seq),/^https:\/\/www\.law\.go\.kr\//);
});
test("review requires attention but does not count as an official version change",()=>{
  const run={checks:[{kind:"REVIEW",code:"NFTC_103"}],changes:[],stats:{nftc:{found:1}}};
  const xs=M.build([],[defs[0]],{nftc:{NFTC_103:found}},run);
  const result=M.overview(xs,run,"2026-12-13T00:30:00+09:00",Date.parse("2026-12-13T01:00:00+09:00"));
  assert.equal(result.attention,1);assert.equal(result.changes,0);assert.equal(result.percent,100);
  assert.equal(M.filter(xs,"all","FOUND","").length,1);
  assert.equal(M.filter(xs,"all","attention","").length,1);
});
test("outdated or legacy runs are not presented as fresh verified changes",()=>{
  const legacy={result:"변경 있음",changes:[{sourceHash:"x"}],stats:{nftc:{error:1}}};
  assert.equal(M.recordInfo(legacy).changes,null);
  assert.equal(M.recordInfo(legacy).missed,1);
  const r=M.overview(rows,data.records[0],"2026-12-01",Date.parse("2026-12-13"));
  assert.ok(r.warning);assert.match(r.label,/36시간/);
});


test("rollback hides stale date as current and reason link is safe",()=>{
  const [x]=M.build([], [defs[0]], {nftc:{NFTC_103:{...found,versionConflict:true,lastVerified:{...found,seq:"2100000290482"}}}}, {checks:[{kind:"REVIEW",code:"NFTC_103"}]});
  assert.equal(x.status,"REVIEW");assert.equal(x.effectiveDate,"");assert.equal(x.source,"");assert.ok(x.prior);
  assert.equal(M.reasonUrl("garbage"),"");assert.match(M.reasonUrl("2100000290710"),/urlMode=admRulRvsInfoR/);
});
