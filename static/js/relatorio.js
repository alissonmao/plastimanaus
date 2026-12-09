/* Em toda tela com tabela ou indicadores: botões "PDF" (imprimir / salvar em PDF) e "Excel" ao lado do título.
   Excel: se a tela já tem exportação pelo servidor (link ?exportar=1, que traz todas as linhas), usa ela;
   senão monta a planilha com as tabelas da tela (uma aba por tabela, valores em R$, % e datas viram número/data).
   PDF: imprime sem menu, filtros e botões, com um cabeçalho (título, filtros usados, data e hora). */
(function () {
  var main = document.querySelector("main");
  if (!main) return;
  function tabelas() {
    return [].slice.call(main.querySelectorAll("table")).filter(function (t) {
      return !t.closest(".abas-fr") && t.offsetParent !== null && t.rows.length > 1;
    });
  }
  if (main.querySelector("form[method=post] input[type=password]")) return;
  var titulo = (document.title || "Relatório").replace(/\s*·\s*Plasti Manaus\s*$/, "").trim();
  var bar = document.createElement("span"); bar.className = "rel-bar nao-imprimir";
  var jaImprime = !!main.querySelector("[onclick*='print()']");
  // exportação que a tela já tem (pelo servidor, com todas as linhas): o botão Excel daqui usa ela e o botão antigo some
  var linkExp = main.querySelector("a[href*='exportar=1']") || [].filter.call(main.querySelectorAll("a, button"), function (e) {
    return /exportar/i.test(e.textContent || "") && !e.closest(".rel-bar");
  })[0];
  if (!jaImprime) bar.appendChild(botao("🖨️ PDF", "Imprimir ou salvar em PDF", function () { window.print(); }));
  if (tabelas().length || linkExp) bar.appendChild(botao("📊 Excel", linkExp ? "Exportar para Excel (todas as linhas)" : "Exportar as tabelas da tela para Excel", function () {
    if (linkExp) { linkExp.click(); return; }
    excel();
  }));
  if (linkExp && !linkExp.hidden) linkExp.style.display = "none";
  if (!bar.children.length) return;
  var h1 = main.querySelector("h1");
  if (h1) h1.appendChild(bar); else main.insertBefore(bar, main.firstChild);

  function botao(txt, dica, fn) {
    var b = document.createElement("button"); b.type = "button"; b.className = "btn sec"; b.textContent = txt; b.title = dica;
    b.addEventListener("click", fn); return b;
  }

  // ---------------- Excel
  function carregar(cb) {
    if (window.XLSX) return cb();
    var s = document.createElement("script"); s.src = "https://cdn.jsdelivr.net/npm/xlsx@0.18.5/dist/xlsx.full.min.js";
    s.onload = cb; s.onerror = function () { alert("Não consegui carregar o gerador de planilha. Confira a internet e tente de novo."); };
    document.head.appendChild(s);
  }
  function valor(cel) {
    var inp = cel.querySelector("input:not([type=checkbox]):not([type=hidden]), select, textarea");
    var t = (inp ? (inp.tagName === "SELECT" ? (inp.options[inp.selectedIndex] || {}).text || "" : inp.value) : cel.innerText || "").replace(/\s+/g, " ").trim();
    t = t.replace(/[⧉×]/g, "").trim();
    var m = t.match(/^(\d{2})\/(\d{2})\/(\d{4})$/);
    if (m) return { v: new Date(+m[3], +m[2] - 1, +m[1]), t: "d", z: "dd/mm/yyyy" };
    var neg = /^\(.*\)$/.test(t) || /^-/.test(t) || /^R\$\s*-/.test(t);
    var n = t.replace(/^\(|\)$/g, "").replace(/^-\s*/, "").replace(/^R\$\s*-?\s*/, "");
    var pct = /%$/.test(n); n = n.replace(/\s*%$/, "").replace(/\s*(kg|km|un|dias|min)$/i, "");
    if (/^\d{1,3}(\.\d{3})*(,\d+)?$|^\d+(,\d+)?$/.test(n)) {
      var x = parseFloat(n.replace(/\./g, "").replace(",", ".")) * (neg ? -1 : 1);
      if (pct) return { v: x / 100, t: "n", z: "0.0%" };
      if (/R\$/.test(t)) return { v: x, t: "n", z: '"R$" #,##0.00;[Red]-"R$" #,##0.00' };
      return { v: x, t: "n", z: /,/.test(n) ? "#,##0.00" : "#,##0" };
    }
    return { v: t, t: "s" };
  }
  function nomeAba(t, i, usados) {
    var c = t.closest(".card"), h = c && c.querySelector("h2, h3");
    var n = ((h && h.textContent) || (i ? "Tabela " + (i + 1) : titulo)).replace(/[\\\/\?\*\[\]:]/g, " ").trim().slice(0, 28) || "Tabela";
    var base = n, k = 2; while (usados[n]) n = base.slice(0, 25) + " " + k++;
    usados[n] = 1; return n;
  }
  function excel() {
    carregar(function () {
      var wb = XLSX.utils.book_new(), usados = {};
      tabelas().forEach(function (t, i) {
        var ws = {}, maxc = 0, r = 0;
        [].forEach.call(t.rows, function (tr) {
          var c = 0;
          [].forEach.call(tr.cells, function (td) {
            var cel = valor(td); if (td.tagName === "TH") cel = { v: (td.innerText || "").trim(), t: "s" };
            ws[XLSX.utils.encode_cell({ r: r, c: c })] = cel;
            c += td.colSpan || 1;
          });
          maxc = Math.max(maxc, c); r++;
        });
        ws["!ref"] = XLSX.utils.encode_range({ s: { r: 0, c: 0 }, e: { r: Math.max(r - 1, 0), c: Math.max(maxc - 1, 0) } });
        ws["!cols"] = Array.from({ length: maxc }, function () { return { wch: 16 }; });
        XLSX.utils.book_append_sheet(wb, ws, nomeAba(t, i, usados));
      });
      var d = new Date(), dt = d.getFullYear() + "-" + ("0" + (d.getMonth() + 1)).slice(-2) + "-" + ("0" + d.getDate()).slice(-2);
      XLSX.writeFile(wb, titulo.replace(/[^\wÀ-ſ -]/g, "").trim() + " " + dt + ".xlsx");
    });
  }

  // ---------------- PDF: cabeçalho com os filtros usados
  var cab = document.createElement("div"); cab.className = "so-impressao";
  main.insertBefore(cab, main.firstChild);
  window.addEventListener("beforeprint", function () {
    var filtros = [];
    main.querySelectorAll("form.filtros label, form.filtros > label").forEach(function (l) {
      var c = l.querySelector("input:not([type=hidden]):not([type=file]), select"); if (!c) return;
      var v = c.type === "checkbox" ? (c.checked ? "sim" : "") : c.tagName === "SELECT" ? [].filter.call(c.options, function (o) { return o.selected; }).map(function (o) { return o.text; }).join(", ") : c.value;
      if (c.type === "date" && v) v = v.split("-").reverse().join("/");
      var rot = (l.childNodes[0] && l.childNodes[0].nodeType === 3 ? l.childNodes[0].textContent : l.textContent.replace(c.textContent || "", "")).trim();
      if (v) filtros.push((rot ? rot + ": " : "") + v);
    });
    var d = new Date();
    cab.innerHTML = "";
    var a = document.createElement("div"); a.textContent = "Plasti Manaus · " + titulo; a.className = "so-imp-tit";
    var b = document.createElement("div"); b.textContent = (filtros.length ? filtros.join(" · ") + " · " : "") + "impresso em " + d.toLocaleDateString("pt-BR") + " " + d.toLocaleTimeString("pt-BR").slice(0, 5);
    cab.appendChild(a); cab.appendChild(b);
  });
})();
