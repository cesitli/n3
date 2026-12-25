/* Ödeme formundan dönüş. Çerçevenin içindeyse üstteki ödeme adımına haber verir (yalnız aynı kaynak);
   tek başına açıldıysa Kredim'e gider. Sonuç burada bilinmez: durum her zaman sunucudan okunur. */
(function () {
  "use strict";
  const ref = location.pathname.split("/").pop();
  if (window.parent !== window) window.parent.postMessage({ n3: "odeme-sonuc", ref }, location.origin);
  else location.replace("/kredim?odeme=" + encodeURIComponent(ref));
})();
