"""Asistan yonlendirici: sohbetteki mesaji acik modullerin eylemlerine baglar (Plan C).

Model mesaji okur ve izinli eylemler listesinden en cok 3 adimlik bir plan onerir (TurnOut.steps).
Cekirdek plani dogrular: eylem bu kullanicinin acik modullerinde mi, argumanlar gecerli mi.
- Okuma eylemleri hemen calisir ve sohbete blok koyar (ekran zarfi, place="chat").
- Yazma eylemleri calismaz; sohbete bir onay blogu konur, plan saklanir. Kullanici "Onayla"ya dokununca
  calisir (POST /v1/assistant/plans/{id}). Model izin veremez, onay yalniz kullanicinin dokunusudur.
"""
