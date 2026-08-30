/* LocalCoder P4 — product settings, model/embedding manager, vector index, GitHub, updates */
(function () {
  "use strict";
  const B = window.LCTBridge;
  if (!B) return;
  const $ = (id) => document.getElementById(id);
  const overlay = $("settingsOverlay");
  let settings = null, vectorPoll = null;

  function fmtBytes(n) {
    n = Number(n || 0); if (!n) return "0 B";
    const units = ["B","KB","MB","GB"]; let i=0;
    while (n >= 1024 && i < units.length-1) { n /= 1024; i++; }
    return `${n.toFixed(i >= 2 ? 1 : 0)} ${units[i]}`;
  }
  function emitSettings(force) {
    window.dispatchEvent(new CustomEvent("lct:product-settings", {detail:{settings:settings || {}, force:!!force}}));
  }
  function fillSettings(d) {
    settings = d.settings || {};
    $("settingsVersion").textContent = `v${d.version || ""}`;
    const ac = settings.autocomplete || {}, ag = settings.agent || {}, em = settings.embedding || {}, vi = settings.vector_index || {};
    $("setAutocomplete").checked = ac.enabled !== false;
    $("setAutocompleteDelay").value = Number(ac.debounce_ms || 1200);
    $("setAutoVerify").checked = ag.auto_verify_default !== false;
    $("setWorktree").checked = !!ag.worktree_default;
    $("setEmbeddingEnabled").checked = !!em.enabled;
    $("setEmbeddingBase").value = em.base_url || "";
    $("setEmbeddingModel").value = em.model || "";
    $("setEmbeddingKey").value = "";
    $("setEmbeddingKey").placeholder = em.api_key_set ? "저장됨 · 변경할 때만 입력" : "unused";
    $("setVectorEnabled").checked = vi.enabled !== false;
    emitSettings(false);
  }
  async function loadSettings() {
    try { fillSettings(await B.api("/api/product/settings")); }
    catch (e) { B.toast("설정 읽기 실패: " + e.message, true); }
  }
  async function saveSettings(searchOnly) {
    const patch = searchOnly ? {
      embedding:{enabled:$("setEmbeddingEnabled").checked,base_url:$("setEmbeddingBase").value.trim(),model:$("setEmbeddingModel").value.trim()},
      vector_index:{enabled:$("setVectorEnabled").checked},
    } : {
      autocomplete:{enabled:$("setAutocomplete").checked,debounce_ms:Number($("setAutocompleteDelay").value||1200)},
      agent:{auto_verify_default:$("setAutoVerify").checked,worktree_default:$("setWorktree").checked},
    };
    if (searchOnly && $("setEmbeddingKey").value.trim()) patch.embedding.api_key = $("setEmbeddingKey").value.trim();
    const d = await B.jpost("/api/product/settings", {settings:patch});
    settings = d.settings || settings; emitSettings(true); B.toast("제품 설정 저장됨");
    if (searchOnly) { await checkEmbedding(); await refreshVector(); }
  }

  function openSettings(tab) {
    overlay.classList.add("on");
    if (tab) selectTab(tab);
    loadSettings(); refreshModels(); checkEmbedding(); refreshVector(); refreshGithub(); refreshUpdate(false); refreshDeployment();
  }
  function closeSettings() { overlay.classList.remove("on"); clearInterval(vectorPoll); vectorPoll=null; }
  function selectTab(name) {
    overlay.querySelectorAll("[data-settings-tab]").forEach((n)=>n.classList.toggle("active", n.dataset.settingsTab===name));
    overlay.querySelectorAll("[data-settings-pane]").forEach((n)=>n.classList.toggle("active", n.dataset.settingsPane===name));
  }
  $("settingsBtn").onclick = () => openSettings("general");
  $("settingsClose").onclick = closeSettings;
  overlay.addEventListener("click", (e)=>{ if (e.target===overlay) closeSettings(); });
  overlay.querySelectorAll("[data-settings-tab]").forEach((n)=>n.onclick=()=>selectTab(n.dataset.settingsTab));
  $("settingsSave").onclick = ()=>saveSettings(false).catch((e)=>B.toast(e.message,true));
  $("settingsSaveSearch").onclick = ()=>saveSettings(true).catch((e)=>B.toast(e.message,true));

  async function refreshModels() {
    const box=$("modelInventory"); box.innerHTML='<div class="settings-note">읽는 중…</div>';
    try {
      const d=await B.api("/api/product/models"); box.innerHTML="";
      (d.items||[]).forEach((m)=>{
        const card=document.createElement("div"); card.className="settings-card" + (m.loaded?" active":"");
        const title=document.createElement("div"); title.className="settings-card-title"; title.textContent=m.label;
        const meta=document.createElement("div"); meta.className="settings-card-meta";
        meta.textContent=`${m.loaded?"● loaded · ":""}${m.on_disk?fmtBytes(m.model_bytes):"모델 없음"} · runtime ${m.runtime_ready?"ready":"missing"} · ${m.expected||""}`;
        const actions=document.createElement("div"); actions.className="settings-actions";
        const use=document.createElement("button"); use.className="mini-btn"; use.textContent=m.loaded?"사용 중":"로드"; use.disabled=!!m.loaded || !m.runtime_ready;
        use.onclick=async()=>{ try { await B.jpost("/api/models/ensure",{id:m.id}); B.toast(`${m.label} 전환 시작`); setTimeout(refreshModels,1500); } catch(e){B.toast(e.message,true);} };
        actions.appendChild(use); card.append(title,meta,actions); box.appendChild(card);
      });
    } catch(e){ box.textContent=e.message; }
  }

  async function checkEmbedding() {
    try { const d=await B.api("/api/product/embedding"), j=d.setup||{}; $("embeddingState").textContent=j.state==="running"?`${j.message||"준비 중"}`:`${d.state} · ${d.model||""}${d.latency_ms?` · ${d.latency_ms}ms`:""}${d.dimensions?` · ${d.dimensions}D`:""}${j.state==="error"?` · 설치 오류 ${j.message}`:""}`; if(j.state==="running") setTimeout(checkEmbedding,1500); }
    catch(e){ $("embeddingState").textContent="오류 · "+e.message; }
  }
  $("embeddingCheck").onclick=checkEmbedding;
  $("embeddingSetup").onclick=async()=>{if(!confirm("Ollama에서 embeddinggemma:300m-qat-q4_0를 준비하고 LocalCoder Embedding 기본값으로 설정할까요?"))return;try{await B.jpost("/api/product/embedding/setup",{});B.toast("Embedding 준비 시작");checkEmbedding();}catch(e){B.toast(e.message,true);}};

  async function refreshVector() {
    try {
      const d=await B.api("/api/vector/status"), b=d.build||{};
      $("vectorState").textContent=b.state==="running" ? `${b.message||"빌드 중"} · ${b.done||0}/${b.total||0}` : `${d.ready?"ready":"empty"} · ${d.files||0} files / ${d.chunks||0} chunks · ${fmtBytes(d.bytes)}`;
      if (b.state==="running" && !vectorPoll) vectorPoll=setInterval(refreshVector,1200);
      if (b.state!=="running" && vectorPoll){clearInterval(vectorPoll);vectorPoll=null;}
    } catch(e){ $("vectorState").textContent="오류 · "+e.message; }
  }
  $("vectorBuild").onclick=async()=>{ try { await B.jpost("/api/vector/index",{action:"build"}); B.toast("Vector Index 빌드 시작"); refreshVector(); } catch(e){B.toast(e.message,true);} };
  $("vectorClear").onclick=async()=>{ if(!confirm("현재 프로젝트의 Persistent Vector Index를 삭제할까요?"))return; try{await B.jpost("/api/vector/index",{action:"clear"});refreshVector();}catch(e){B.toast(e.message,true);} };

  async function refreshGithub(){
    try{const d=await B.api("/api/github/status"); $("githubState").textContent=d.ready?`ready · ${d.github_repo} · ${d.account||"authenticated"} · ${d.branch||""}`:`${d.git?"git":"not git"} · ${d.github_repo||"GitHub remote 없음"} · gh ${d.gh_installed?(d.authenticated?"authenticated":"auth 필요"):"미설치"}`;}
    catch(e){$("githubState").textContent="오류 · "+e.message;}
  }
  $("githubRefresh").onclick=refreshGithub;
  $("githubPreview").onclick=async()=>{try{const d=await B.jpost("/api/github/pr",{action:"preview"});$("githubPrTitle").value=d.title||"";$("githubPrBody").value=d.body||"";$("githubPrBox").hidden=false;}catch(e){B.toast(e.message,true);}};
  $("githubPrCreate").onclick=async()=>{if(!confirm("현재 branch로 GitHub Pull Request를 실제 생성할까요?"))return;try{const d=await B.jpost("/api/github/pr",{action:"create",confirm:true,title:$("githubPrTitle").value,body:$("githubPrBody").value,base:$("githubPrBase").value});B.toast("PR 생성됨 · "+(d.url||"완료"));}catch(e){B.toast("PR 생성 실패: "+e.message,true);}};

  async function refreshUpdate(remote){
    try{const d=await B.api("/api/update/status"+(remote?"?remote=1":""));$("updateState").textContent=`v${d.version} · ${d.install_type} · ${d.message||""}${d.dirty?" · local changes":""}`;$("updateApply").hidden=!(d.git&&d.update_available&&!d.dirty);}
    catch(e){$("updateState").textContent="오류 · "+e.message;}
  }
  $("updateCheck").onclick=()=>refreshUpdate(true);
  $("updateApply").onclick=async()=>{if(!confirm("LocalCoder 자체를 git pull --ff-only로 업데이트할까요? 실행 중 작업은 먼저 저장하세요."))return;try{await B.jpost("/api/update",{action:"apply",confirm:true});B.toast("업데이트 적용됨 · 코드 재로딩을 권장합니다");refreshUpdate(false);}catch(e){B.toast(e.message,true);}};


  async function refreshDeployment(){
    try{
      const d=await B.api("/api/deployment/status"), p=d.paths||{}, t=d.tools||{};
      $("deploymentState").textContent=`${d.mode} · ${d.ready_for_coder?"Coder 실행 준비":"준비 필요"} · disk ${(Number((d.disk||{}).free_bytes||0)/1073741824).toFixed(1)}GB free${(d.blockers||[]).length?` · ${d.blockers.join(", ")}`:""}`;
      $("deploymentPaths").textContent=`Program: ${p.app_root||""}\nData: ${p.data_root||""}\nModels: ${p.models_root||""}`;
      const box=$("deploymentChecks"); box.innerHTML="";
      const rows=[
        ["Python",t.python?.ready,t.python?.version||t.python?.path||""],
        ["Git",t.git?.ready,t.git?.path||"미설치"],
        ["ripgrep",t.rg?.ready,t.rg?.path||"미설치"],
        ["Ollama",t.ollama?.ready,t.ollama?.embeddinggemma?"embeddinggemma 설치됨":(t.ollama?.ready?"실행 가능":"미설치")],
        ["GitHub CLI",t.gh?.ready,t.gh?.path||"선택 기능"],
      ];
      (d.models||[]).forEach((m)=>rows.push([m.label,!!m.runtime_ready&&!!m.model_ready,`runtime ${m.runtime_ready?"ready":"missing"} · model ${m.model_ready?"ready":"download on first use"}`]));
      rows.forEach(([name,ok,detail])=>{const card=document.createElement("div");card.className="settings-card"+(ok?" active":"");card.innerHTML=`<div class="settings-card-title">${ok?"✓":"△"} ${name}</div><div class="settings-card-meta"></div>`;card.querySelector(".settings-card-meta").textContent=detail;box.appendChild(card);});
      $("firstRunComplete").disabled=!!d.first_run?.completed;
      $("firstRunComplete").textContent=d.first_run?.completed?"초기 설정 완료됨":"초기 설정 완료";
      return d;
    }catch(e){$("deploymentState").textContent="진단 오류 · "+e.message;return null;}
  }
  $("deploymentRefresh").onclick=refreshDeployment;
  $("firstRunComplete").onclick=async()=>{try{await B.jpost("/api/deployment/first-run",{action:"complete"});B.toast("First Run 완료 상태 저장됨");refreshDeployment();}catch(e){B.toast(e.message,true);}};
  $("firstRunReset").onclick=async()=>{try{await B.jpost("/api/deployment/first-run",{action:"reset"});B.toast("First Run Wizard 상태 초기화됨");refreshDeployment();}catch(e){B.toast(e.message,true);}};
  $("deploymentBackup").onclick=async()=>{try{$("deploymentBackupState").textContent="백업 생성 중…";const d=await B.jpost("/api/deployment/backup",{});$("deploymentBackupState").textContent=`${d.files} files · ${d.path}`;B.toast("사용자 데이터 백업 완료");}catch(e){$("deploymentBackupState").textContent=e.message;B.toast(e.message,true);}};
  $("deploymentRestore").onclick=async()=>{const path=$("deploymentRestorePath").value.trim();if(!path)return B.toast("복원할 ZIP 경로를 입력하세요",true);if(!confirm("현재 사용자 설정/대화 일부를 백업 ZIP 내용으로 복원할까요? 모델은 건드리지 않습니다."))return;try{const d=await B.jpost("/api/deployment/restore",{path,confirm:true});$("deploymentBackupState").textContent=`복원 ${d.restored_files} files · WebUI 재시작 권장`;B.toast("백업 복원 완료 · 재시작 권장");}catch(e){B.toast(e.message,true);}};

  // Installed/portable builds use this settings sheet as the First Run Wizard.
  setTimeout(async()=>{const d=await refreshDeployment();if(d && d.mode!=="source" && !d.first_run?.completed){openSettings("deployment");}},700);

  loadSettings();
})();
