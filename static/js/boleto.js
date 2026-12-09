/* Código de barras do boleto (Intercalado 2 de 5, padrão Febraban) desenhado em SVG e botão Copiar.
   <svg class="cod-barras" data-barras="44 dígitos"></svg> · <button data-copiar="texto">Copiar</button> */
(function () {
  var P = ["nnwwn", "wnnnw", "nwnnw", "wwnnn", "nnwnw", "wnwnn", "nwwnn", "nnnww", "wnnwn", "nwnwn"];
  function desenhar(svg) {
    var d = svg.dataset.barras || "";
    if (!/^\d{44}$/.test(d)) return;
    var seq = "nnnn", x = 0, h = 50, out = "";   // início: barra e espaço finos, duas vezes
    for (var i = 0; i < 44; i += 2) {
      var a = P[+d[i]], b = P[+d[i + 1]];
      for (var k = 0; k < 5; k++) seq += a[k] + b[k];
    }
    seq += "wnn";                                 // fim: barra larga, espaço fino, barra fina
    for (var j = 0; j < seq.length; j++) {
      var w = seq[j] === "w" ? 3 : 1;
      if (j % 2 === 0) out += '<rect x="' + x + '" y="0" width="' + w + '" height="' + h + '"/>';
      x += w;
    }
    svg.setAttribute("viewBox", "0 0 " + x + " " + h);
    svg.setAttribute("preserveAspectRatio", "none");
    svg.innerHTML = out;
  }
  document.querySelectorAll("svg.cod-barras").forEach(desenhar);
  document.addEventListener("click", function (e) {
    var b = e.target.closest("[data-copiar]");
    if (!b) return;
    e.preventDefault();
    var t = b.dataset.copiar, ok = function () { var o = b.textContent; b.textContent = "Copiado ✓"; setTimeout(function () { b.textContent = o; }, 1500); };
    if (navigator.clipboard) navigator.clipboard.writeText(t).then(ok, function () { prompt("Copie o código:", t); });
    else prompt("Copie o código:", t);
  });
})();
