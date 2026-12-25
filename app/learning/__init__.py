"""Yerel model (Bilge) 1. asama: degerlendirme kumesi ve anonim ornek hatti (Anayasa 16.1, 16.3-16.5).

Bu paket model calistirmaz; ileride gelecek yerel katmanlarin (gomme siniflayici, kucuk model) olculecegi zemini
kurar. Yeni sunucu gerektirmez.

  evals/niyet_v1.jsonl        elle yazilmis, surumlu altin kume (kisisel veri yok). Her katman ayni kumeyle olculur.
  app/learning/evalset.py     altin kumeyi okur ve etiketleri islem sozlugu, katalog ve hassas konu listesiyle denetler
  app/learning/layers.py      olculecek katmanlar: kural (katman 0) ve buyuk model (katman 3); yerel katmanlar
                              ayni arayuzle eklenir (predict -> Prediction)
  app/learning/evaluate.py    python -m app.learning.evaluate: katman basina kapsama ve dogruluk raporu
  app/learning/dataset.py     anonim orneklerden (034) egitim ve degerlendirme dosyalari
  app/learning/export.py      python -m app.learning.export: veri setini yonetici baglantisiyla disari yazar

Egitim ve degerlendirme ayri tutulur (16.3): her ornegin kumesi kimliginden bir kez ve kalici olarak belirlenir
(052, `learning_samples.split`); disa aktarimda degerlendirme kumesindeki ya da altin kumedeki metnin aynisi
egitim dosyasina yazilmaz. Kisisel bilgi agirliklara yazilmaz (16.4): ornekler zaten anonimdir, hafiza ve
profil hic okunmaz.
"""
