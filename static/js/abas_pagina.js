// Abas de uma página (Financeiro → Visão geral): mostra uma aba por vez; os filtros de cima valem para todas.
// A aba escolhida fica guardada no navegador e no endereço (#aba=...). Âncoras antigas (#lancamentos) abrem a aba certa.
(() => {
  const me = document.currentScript, nav = document.querySelector(me.dataset.abas);
  if (!nav) return;
  const chave = me.dataset.chave || "aba-pagina", ancoras = JSON.parse(me.dataset.ancoras || "{}");
  const panes = [...document.querySelectorAll(".lv-aba[data-pane]")];
  // painel "Situação das contas" vai para a aba Contas em aberto
  const mover = document.querySelector('[data-pane="situacao-mover"]'), alvo = document.getElementById("paneSituacao");
  if (mover && alvo) { while (mover.firstChild) alvo.appendChild(mover.firstChild); mover.remove(); }
  const ok = a => nav.querySelector(`[data-aba="${a}"]`);
  const doHash = () => { const h = location.hash.replace("#", ""); const m = h.match(/aba=([\w-]+)/); if (m && ok(m[1])) return m[1]; return ancoras[h] && ok(ancoras[h]) ? ancoras[h] : null; };
  let aba = doHash() || (() => { try { const g = localStorage.getItem(chave); return ok(g) ? g : null; } catch (e) { return null; } })() || nav.querySelector("[data-aba]").dataset.aba;
  function mostrar() {
    document.querySelectorAll(".lv-aba[data-pane]").forEach(p => { p.hidden = p.dataset.pane !== aba; });
    nav.querySelectorAll("[data-aba]").forEach(b => { b.classList.toggle("on", b.dataset.aba === aba); b.setAttribute("aria-selected", b.dataset.aba === aba); });
    requestAnimationFrame(() => { if (window.Chart) Object.values(Chart.instances || {}).forEach(c => { try { c.resize(); } catch (e) {} }); });
  }
  nav.addEventListener("click", e => { const b = e.target.closest("[data-aba]"); if (!b) return; aba = b.dataset.aba;
    try { localStorage.setItem(chave, aba); } catch (x) {}
    history.replaceState(null, "", `${location.pathname}${location.search}#aba=${aba}`); mostrar(); });
  window.addEventListener("hashchange", () => { const a = doHash(); if (a) { aba = a; mostrar(); } });
  // links internos que recarregam a página (filtros, paginação) levam a aba junto
  document.addEventListener("click", e => { const a = e.target.closest("a[href^='?']"); if (a && !a.hash) a.href = a.getAttribute("href").split("#")[0] + `#aba=${aba}`; }, true);
  mostrar();
})();
