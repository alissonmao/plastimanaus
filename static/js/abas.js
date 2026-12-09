/* Abas no topo do conteúdo, como na Rainha.
   1ª aba = a tela aberta (ao entrar no sistema, a tela Hoje). Depois vêm as telas da Rotina (as marcadas com ☆, fixas)
   e as abertas pelo ⧉ do menu (ficam guardadas neste navegador, até 8, fecham no ×).
   Cada aba abre a tela num quadro sem o menu (html.emb); só carrega no primeiro clique. No celular, as abas da Rotina são links. */
(function () {
  if (window.top !== window.self) return;
  var main = document.querySelector("main"), el = document.getElementById("rotina-abas");
  if (!main || !el) return;
  var rotina = JSON.parse(el.textContent || "[]");
  var me = document.currentScript, CHAVE = "abas_erp:" + (me && me.dataset.usuario), MAX = 8, frames = {};
  var mouse = matchMedia("(hover:hover) and (pointer:fine)").matches;
  var st; try { st = JSON.parse(localStorage.getItem(CHAVE)) || {}; } catch (e) { st = {}; }
  st.extras = (st.extras || []).filter(function (a) { return a && a.id && a.url && a.url.charAt(0) === "/"; });
  var aqui = location.pathname;
  var abas = rotina.filter(function (r) { return r.url !== aqui; }).map(function (r) { return { id: "r:" + r.url, url: r.url, titulo: r.titulo, fixa: true }; });
  var nav = performance.getEntriesByType && performance.getEntriesByType("navigation")[0];
  if (!nav || nav.type !== "reload" || !todas().some(function (a) { return a.id === st.ativa; })) st.ativa = "main";
  function todas() { return abas.concat(st.extras); }
  function salvar() { try { localStorage.setItem(CHAVE, JSON.stringify(st)); } catch (e) {} }
  function limpo(t) { return (t || "").replace(/\s*·\s*Plasti Manaus\s*$/, "").trim() || "Tela"; }
  var bar = document.createElement("div"); bar.className = "abas-sis"; bar.setAttribute("role", "tablist");
  var box = document.createElement("div"); box.className = "abas-fr";
  main.prepend(box); main.prepend(bar);
  function altura() { var f = frames[st.ativa]; if (f) f.style.height = Math.max(400, innerHeight - f.getBoundingClientRect().top - 8) + "px"; }
  function frame(a) {
    if (frames[a.id]) return frames[a.id];
    var f = document.createElement("iframe"); f.title = a.titulo; f.src = a.url;
    f.addEventListener("load", function () { try {
      if (!a.fixa) { a.url = f.contentWindow.location.pathname + f.contentWindow.location.search; a.titulo = limpo(f.contentWindow.document.title); salvar(); desenhar(); }
    } catch (e) {} });
    box.appendChild(f); frames[a.id] = f; return f;
  }
  function desenhar() {
    bar.textContent = "";
    [{ id: "main", titulo: limpo(document.title) }].concat(todas()).forEach(function (a) {
      var b = document.createElement(mouse || a.id === "main" ? "button" : "a");
      if (b.tagName === "A") b.href = a.url; else b.type = "button";
      b.setAttribute("role", "tab"); b.title = a.titulo; b.className = (a.id === st.ativa ? "on " : "") + (a.fixa ? "fixa" : "");
      var t = document.createElement("span"); t.textContent = (a.fixa ? "★ " : "") + a.titulo; b.appendChild(t);
      if (!a.fixa && a.id !== "main") {
        var x = document.createElement("i"); x.textContent = "×"; x.title = "Fechar aba";
        x.addEventListener("click", function (e) { e.stopPropagation(); e.preventDefault(); fechar(a.id); }); b.appendChild(x);
      }
      if (b.tagName === "BUTTON") b.addEventListener("click", function () { ativar(a.id); });
      bar.appendChild(b);
    });
    bar.hidden = !todas().length;
  }
  function ativar(id) {
    st.ativa = id; salvar();
    main.classList.toggle("aba-on", id !== "main");
    Object.keys(frames).forEach(function (k) { frames[k].hidden = k !== id; });
    var a = todas().filter(function (x) { return x.id === id; })[0]; if (a) frame(a).hidden = false;
    desenhar(); altura();
  }
  function fechar(id) {
    var i = st.extras.findIndex(function (a) { return a.id === id; }); if (i < 0) return;
    st.extras.splice(i, 1); if (frames[id]) { frames[id].remove(); delete frames[id]; }
    if (st.ativa === id) st.ativa = "main";
    ativar(st.ativa);
  }
  function abrir(url, titulo) {
    var ja = todas().filter(function (a) { return a.url === url; })[0];
    if (ja) return ativar(ja.id);
    if (st.extras.length >= MAX) { alert("Já tem " + MAX + " abas abertas. Feche uma (×) para abrir outra."); return; }
    var a = { id: Date.now().toString(36), url: url, titulo: titulo || "Tela" }; st.extras.push(a); ativar(a.id);
  }
  window.abaSistema = abrir;
  if (mouse) document.querySelectorAll("nav.side a[href], .abas-tela a[href]").forEach(function (a) {
    if (a.getAttribute("href").charAt(0) !== "/" || a.getAttribute("href").indexOf("/admin") === 0) return;
    var b = document.createElement("span"); b.className = "nova-aba"; b.textContent = "⧉"; b.title = "Abrir em aba";
    var rot = a.textContent.trim();
    b.addEventListener("click", function (e) { e.preventDefault(); e.stopPropagation(); var u = new URL(a.href, location.href); abrir(u.pathname + u.search, rot); });
    a.appendChild(b);
  });
  addEventListener("resize", altura);
  ativar(st.ativa);
})();
