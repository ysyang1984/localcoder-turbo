/* LocalCoder P3.3 — semantic search status + auto verify/fix UX */
(function () {
  "use strict";
  const B = window.LCTBridge;
  if (!B) return;
  const $ = (id) => document.getElementById(id);
  const btn = $("autoVerifyToggle");
  if (!btn) return;

  try {
    const saved = localStorage.getItem("lct-auto-verify");
    B.state.autoVerify = saved == null ? true : saved === "1";
  } catch (e) { B.state.autoVerify = true; }

  function paint() {
    btn.classList.toggle("active", !!B.state.autoVerify);
    btn.textContent = B.state.autoVerify ? "Auto Verify ON" : "Auto Verify";
    btn.title = B.state.autoVerify
      ? "변경 후 추천 테스트 자동 실행 · Worktree에서는 실패 시 최대 2회 자동 수정"
      : "자동 검증 꺼짐 · 클릭해 켜기";
  }
  btn.onclick = () => {
    B.state.autoVerify = !B.state.autoVerify;
    try { localStorage.setItem("lct-auto-verify", B.state.autoVerify ? "1" : "0"); } catch (e) {}
    paint();
    B.toast(B.state.autoVerify
      ? "Auto Verify 켬 · Worktree에서는 테스트 실패 시 최대 2회 자동 수정"
      : "Auto Verify 끔");
  };
  paint();
  window.addEventListener("lct:product-settings", (ev) => {
    const detail = ev.detail || {}, cfg = (detail.settings || {}).agent || {};
    const force = !!detail.force;
    let hasLocal = false;
    try { hasLocal = localStorage.getItem("lct-auto-verify") !== null; } catch (e) {}
    if (force || !hasLocal) {
      B.state.autoVerify = cfg.auto_verify_default !== false;
      try { localStorage.setItem("lct-auto-verify", B.state.autoVerify ? "1" : "0"); } catch (e) {}
      paint();
    }
  });

  window.addEventListener("lct:verification", (ev) => {
    const e = ev.detail || {};
    if (e.type === "verification_start") {
      btn.classList.add("busy");
      btn.textContent = "검증 중…";
    } else if (e.type === "verification_repair") {
      btn.classList.add("busy", "warn");
      btn.textContent = `자동 수정 ${Number(e.round || 1)}회`;
    } else if (e.type === "verification_complete" || e.type === "verification_summary") {
      btn.classList.remove("busy", "warn");
      paint();
      if (e.type === "verification_complete") {
        if (e.status === "passed") B.toast(`자동 검증 PASS · 수정 ${Number(e.repair_rounds || 0)}회`);
        else if (e.status === "failed") B.toast("자동 검증 실패 · 결과를 확인하세요.", true);
      }
    }
  });
})();
