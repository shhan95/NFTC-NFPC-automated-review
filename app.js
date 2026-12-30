"use strict";
const $ = id => document.getElementById(id);
const M = globalThis.FireModel;
const esc = v => String(v ?? "").replace(/[&<>"']/g, c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"})[c]);
const icon = id => '<svg aria-hidden="true"><use href="#i-'+id+'"/></svg>';
const chev = '<svg class="chev" aria-hidden="true"><use href="#i-chevron"/></svg>';
const badge = ([cls,label]) => '<span class="badge '+cls+'">'+esc(label)+'</span>';
const statusBadge = s => badge(M.STATUS[s] || M.STATUS.NOT_FOUND);
const txt = (id,v) => {$(id).textContent=v;};
const PAGE_SIZE = 8;
const HISTORY_SIZE = 5;
const state = {family:"all", status:"all", query:"", page:1, visibleLogs:HISTORY_SIZE, rows:[], records:[], log:null, errors:[]};

function renderOverview() {
  const counts = M.overview(state.rows,state.records[0],state.log?.lastRun);
  const partial = [0,1,2].some(i=>state.errors.includes(i));
  if(partial){counts.percent=null;counts.warning=true;counts.label="일부 자료가 누락되어 전체 조회율을 표시할 수 없습니다.";}
  txt("latestResult",counts.label);
  document.querySelector(".hero").dataset.state=counts.warning ? "warning" : "normal";
  txt("lastRun","최근 점검 · "+M.dateText(state.log?.lastRun));
  txt("totalCount",state.rows.length || "—");
  txt("totalNote","NFPC "+state.rows.filter(x=>x.family==="nfpc").length+" · NFTC "+state.rows.filter(x=>x.family==="nftc").length);
  txt("foundCount",state.rows.length ? counts.found : "—");
  txt("attentionCount",state.rows.length ? counts.attention : "—");
  txt("changeCount",counts.changes ?? "—");
  txt("coverageRate",counts.percent === null ? "—" : counts.percent+"%");
  txt("coverageCaption",state.rows.length && !partial ? counts.found+" / "+state.rows.length+"개 문서 확인" : "확인된 조회 결과 없음");
  $("coverageRing").style.setProperty("--rate",(counts.percent ?? 0)+"%");
  $("coverageRing").setAttribute("aria-label",counts.percent===null ? "조회 확인율 미확인" : "조회 확인율 "+counts.percent+"퍼센트");
}

function renderRegistry() {
  const rows=M.filter(state.rows,state.family,state.status,state.query);
  const pages=Math.max(1,Math.ceil(rows.length/PAGE_SIZE));
  state.page=Math.min(state.page,pages);
  txt("resultCount",rows.length+"개 기준"+(state.status==="attention" ? " · 조회 보류" : ""));
  $("resetFilters").hidden=state.family==="all" && state.status==="all" && !state.query;
  $("pagination").hidden=pages<=1;
  txt("pageLabel",state.page+" / "+pages);
  $("prevPage").disabled=state.page<=1;
  $("nextPage").disabled=state.page>=pages;
  $("stdList").innerHTML=rows.slice((state.page-1)*PAGE_SIZE,state.page*PAGE_SIZE).map(row=>
    '<button type="button" class="item" data-code="'+esc(row.code)+'"><span><span class="code">'+esc(M.codeText(row.code))+
    '</span><span class="name">'+esc(row.title)+'</span>'+
    (row.effectiveDate ? '<span class="subline">시행 '+esc(row.effectiveDate)+'</span>' : '')+
    '</span>'+statusBadge(row.status)+chev+'</button>').join("") ||
    '<p class="empty">'+(state.rows.length ? "조건에 맞는 기준이 없습니다." : "기준 목록을 불러올 수 없습니다.")+'</p>';
}

function renderHistory() {
  $("logList").innerHTML=state.records.slice(0,state.visibleLogs).map((record,i)=>{
    const info=M.recordInfo(record);
    const brief=info.current ? "전일 대비 개정 "+info.changes+"건 · 미조회 "+info.missed+"건 · 별도 조회 보류 "+info.reviews+"건" :
      info.missed ? "조회 미확인 "+info.missed+"건 · 이전 점검 기록" : "이전 점검 기록";
    return '<button type="button" class="log-item" data-run="'+i+'"><span><strong>'+esc(record.checkedAt ? M.dateText(record.checkedAt) : record.date || "날짜 미기록")+
      '</strong>'+badge(info.label)+'<span class="subline">'+esc(brief)+'</span></span>'+chev+'</button>';
  }).join("") || '<p class="empty">불러온 점검 이력이 없습니다.</p>';
  $("moreLogs").hidden=state.visibleLogs>=state.records.length;
}

function openDialog(type,title,intro,body) {
  txt("dlgType",type);txt("dlgTitle",title);txt("dlgIntro",intro);
  $("dlgBody").innerHTML=body;
  const dialog=$("detailDialog");
  if (!dialog.open) dialog.showModal();
  dialog.scrollTop=0;
}
const officialButton=(url,label)=>url ? '<a class="official" href="'+esc(url)+'" target="_blank" rel="noopener noreferrer">'+esc(label)+icon("external")+'</a>':"";
const notice=(text)=>'<p class="note">'+esc(text)+'</p>';
function showStandard(code) {
  const row=state.rows.find(x=>x.code===code);
  if (!row) return;
  const kv=[["발령번호",row.noticeNo],["제·개정 구분",row.revisionType],["발령일",row.announceDate],
    ["시행일",row.effectiveDate],["조회 시각",M.dateText(row.checkedAt)]];
  const details='<dl class="kv">'+kv.map(([k,v])=>'<div><dt>'+esc(k)+'</dt><dd>'+esc(v || "—")+'</dd></div>').join("")+'</dl>';
  let links=officialButton(row.source,"국가법령정보센터 원문");
  if (!links && row.prior) links=notice("아래는 마지막 확인본입니다. 이번 점검에서 현행 여부를 확인하지 못했습니다.")+
    officialButton(M.official(row.prior.htmlUrl,row.prior.seq),"마지막 확인본 열기");
  if (!links && row.reference) links=officialButton(row.reference,"직접 확인한 참고 원문");
  openDialog("OFFICIAL STANDARD",M.codeText(row.code),row.title,statusBadge(row.status)+
    '<div style="height:12px"></div>'+details+(row.reason ? notice(row.reason) : "")+
    (links || '<p class="subline">검증된 원문 링크를 확인하지 못했습니다.</p>'));
}

function showRecord(i) {
  const r=state.records[i];
  if (!r) return;
  const info=M.recordInfo(r);
  const pending=Object.values(state.log?.pendingDetails || {});
  const confirmed=M.recordAmendments(r);
  const entries=[...confirmed];
  const other=[...(r.changes || []),...(r.detailUpdates || []),...(r.checks || [])];
  if(i===0)other.push(...pending);
  for(const e of other) {
    if(!entries.some(x=>M.eventKey(x)===M.eventKey(e) && x.kind===e.kind))entries.push(e);
  }
  const renderEntry=e=>{
    const isAmended=confirmed.some(x=>M.eventKey(x)===M.eventKey(e)&&M.confirmedAmendment(e));
    const tag=isAmended ? badge(["change","개정"]) : e.versionConflict ? badge(["neutral","구버전 재조회 · 개정 아님"]) :
      e.kind==="VERSION_CHANGE" ? badge(["neutral",M.confirmedAmendment(e)?"기존 개정 기록":"개정 집계 제외 · 원문 대기"]) :
      e.kind==="REVIEW" ? statusBadge("REVIEW") : e.kind==="LOOKUP" ? statusBadge(e.status) :
      e.kind==="NEW_STANDARD" ? badge(["neutral","신규 기준 등록"]) : badge(["neutral","이전 기록"]);

    const link=e.kind==="VERSION_CHANGE" || e.kind==="REVIEW" || e.kind==="NEW_STANDARD" ? officialButton(M.official(e.url),"공식 원문") : "";
    const oldLink=officialButton(M.official(e.previousUrl,e.previousSeq),e.versionConflict ? "앞서 감지된 버전" : "개정 전 원문");
    const reasonLink=e.kind==="VERSION_CHANGE" ? officialButton(M.reasonUrl(e.seq),"제·개정이유 공식 원문") : "";
    const reasonLabel=e.reasonSource==="USER_SCREENSHOT" ? "제·개정이유 및 주요내용 (공식 화면에서 확인된 범위)" : "공식 제·개정이유 및 주요내용";
    const reasonBlock=e.officialReason ? '<div class="note" style="white-space:pre-wrap"><strong>'+esc(reasonLabel)+'</strong><p>'+esc(M.deduplicateReason(e.officialReason))+'</p></div>' :
      e.kind==="VERSION_CHANGE" ? notice("공식 제·개정이유 조회 대기. 아래 공식 원문에서 확인할 수 있습니다.") : "";
    const dateLabel=e.versionConflict ? "재조회된 구버전 시행일" : "시행일";
    const dateText=e.previousEffectiveDate && e.effectiveDate && !e.versionConflict ? esc(e.previousEffectiveDate)+" → "+esc(e.effectiveDate) : esc(e.effectiveDate);

    const diff=(e.detail||[]).map(x=>'<div class="note" style="white-space:pre-wrap"><strong>'+esc(x.type)+'</strong><p>개정 전: '+esc(x.before)+'</p><p>개정 후: '+esc(x.after)+'</p></div>').join("");
    const previewNotice=M.detailPreviewNotice(e);
    const detailNote=previewNotice ? notice(previewNotice) : "";
    return '<li><span class="code">'+esc(M.codeText(e.code))+'</span> '+tag+'<strong>'+esc(e.title)+'</strong>'+
      (e.effectiveDate ? '<p>'+dateLabel+' '+dateText+'</p>' : '')+(e.noticeNo ? '<p>발령번호 '+esc(e.noticeNo)+'</p>' : '')+reasonBlock+(e.reason ? '<p>'+esc(e.reason)+'</p>' : '')+detailNote+diff+oldLink+link+reasonLink+'</li>';
  };
  const main=confirmed.map(renderEntry).join("");
  const operational=entries.filter(e=>!confirmed.some(x=>M.eventKey(x)===M.eventKey(e) && x.kind===e.kind)).map(renderEntry).join("");
  const body=(info.current ? '<p class="subline">비교 기준: '+esc(r.comparisonDate||"이전 기록 미확보")+' · 전일 대비 신규 개정 '+info.changes+'건 · 미조회 '+info.missed+'건</p>' :
    notice("이전 점검 기록입니다."))+
    (main ? '<ul class="events">'+main+'</ul>' : '<p class="empty">전일 대비 신규 개정 미감지</p>')+
    (operational ? '<details><summary>별도 조회 기록 (개정 집계 제외)</summary><ul class="events">'+operational+'</ul></details>' : "");
  openDialog("RUN HISTORY",(r.date || "점검")+" 점검 기록",M.dateText(r.checkedAt),body);
}

function setFilters(family,status,query) {
  Object.assign(state,{family,status,query,page:1});
  $("statusFilter").value=status;
  $("searchInput").value=query;
  for(const button of $("familyFilter").querySelectorAll("button[data-family]")) button.setAttribute("aria-pressed",String(button.dataset.family===family));
  renderRegistry();
}
function bind() {
  $("familyFilter").addEventListener("click",e=>{const b=e.target.closest("[data-family]");if(b)setFilters(b.dataset.family,state.status,state.query);});
  $("statusFilter").addEventListener("change",e=>setFilters(state.family,e.target.value,state.query));
  $("searchInput").addEventListener("input",e=>{state.query=e.target.value;state.page=1;renderRegistry();});
  $("resetFilters").addEventListener("click",()=>{setFilters("all","all","");$("searchInput").focus();});
  for(const id of ["prevPage","nextPage"]) $(id).addEventListener("click",()=>{state.page+=id==="prevPage" ? -1 : 1;renderRegistry();});
  $("stdList").addEventListener("click",e=>{const item=e.target.closest("[data-code]");if(item)showStandard(item.dataset.code);});
  $("logList").addEventListener("click",e=>{const run=e.target.closest("[data-run]");if(run)showRecord(Number(run.dataset.run));});
  $("moreLogs").addEventListener("click",()=>{state.visibleLogs+=HISTORY_SIZE;renderHistory();});
  $("dlgClose").addEventListener("click",()=>$("detailDialog").close());
  $("detailDialog").addEventListener("click",e=>{if(e.target===$("detailDialog"))$("detailDialog").close();});
  for(const link of document.querySelectorAll("[data-jump]")) link.addEventListener("click",()=>setFilters("all",link.dataset.jump,""));
  document.querySelector("[data-latest]").addEventListener("click",e=>{if(state.records.length){e.preventDefault();showRecord(0);}});
  $("downloadBtn").addEventListener("click",()=>{
    if(!state.log)return;
    const url=URL.createObjectURL(new Blob([JSON.stringify(state.log,null,2)],{type:"application/json;charset=utf-8"}));
    const a=document.createElement("a");a.href=url;a.download="data.json";a.click();setTimeout(()=>URL.revokeObjectURL(url),3000);
  });
}
async function read(file) {
  const r=await fetch("./"+file,{cache:"no-store"});
  if(!r.ok)throw new Error(file);
  return r.json();
}
async function init() {
  bind();
  const files=["standards_nfpc.json","standards_nftc.json","snapshot.json","data.json"];
  const results=await Promise.allSettled(files.map(read));
  const names=["NFPC 목록","NFTC 목록","조회 결과","점검 이력"];
  const failed=(i)=>results[i].status!=="fulfilled";
  const sets=results.map(r=>r.value || {});
  if(!Array.isArray(sets[0].items))state.errors.push(0);
  if(!Array.isArray(sets[1].items))state.errors.push(1);
  if(failed(2) || !sets[2].nfpc || !sets[2].nftc)state.errors.push(2);
  if(failed(3) || !Array.isArray(sets[3].records))state.errors.push(3);
  state.log=state.errors.includes(3) ? null : sets[3];
  state.records=M.decorateRecords(state.log?.records || []);
  state.rows=M.build(Array.isArray(sets[0].items) ? sets[0].items : [],Array.isArray(sets[1].items) ? sets[1].items : [],sets[2],state.records[0]);
  if(state.errors.length){
    $("loadError").hidden=false;
    txt("loadError",state.errors.map(i=>names[i]).join(", ")+"을(를) 모두 불러오지 못했습니다. 아래 수치는 확인 가능한 자료만 반영합니다.");
  }
  $("downloadBtn").disabled=!state.log;
  for(const id of ["logList","stdList"]) $(id).setAttribute("aria-busy","false");
  renderOverview();renderRegistry();renderHistory();
}
init();

