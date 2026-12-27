"""Deneme icin tedarikci siparis hizmeti ve kargo hizmeti (app/supply/gates.py): kurallari belgelerindeki gibi, agsiz.
Gercek hizmete hicbir istek gitmez."""
import json

import httpx

BAYI, KARGO = "bayi_deneme_anahtari_1234567890", "kargo_deneme_anahtari_1234567890"


class Hizmet:
    def __init__(self):
        self.stock, self.unit, self.pack, self.balance, self.companies = 50, 101.0, 5.0, 10_000.0, ["ARAS", "SURAT"]
        self.orders: dict[str, dict] = {}          # siparis no -> kayit
        self.labels: dict[str, dict] = {}          # barkod -> kayit
        self._once: dict[str, tuple[str, dict]] = {}
        self.calls: list[tuple[str, str]] = []
        self.lost: set[str] = set()                # bu yolun ilk cevabi yolda kaybolur (is yapilmistir)
        self.down = False
        self.quoted = 0                            # son sorulan desi

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._answer)

    def posts(self, path: str) -> int:
        return sum(1 for m, p in self.calls if m == "POST" and p.endswith(path))

    def _answer(self, r: httpx.Request) -> httpx.Response:
        self.calls.append((r.method, r.url.path))
        if self.down:
            raise httpx.ConnectTimeout("kapali", request=r)
        body = json.loads(r.content) if r.content else {}
        out = (self._shop if r.url.host == "akillibayi.com.tr" else self._cargo)(r, body)
        if r.url.path in self.lost:
            self.lost.discard(r.url.path)
            raise httpx.ReadTimeout("cevap yolda kayboldu", request=r)
        return out

    @staticmethod
    def _no(status: int, code: str, **details) -> httpx.Response:
        return httpx.Response(status, json={"ok": False, "error": {"code": code, "message": code, "details": details}})

    def _shop(self, r: httpx.Request, b: dict) -> httpx.Response:
        path = r.url.path.removeprefix("/api/v1/dealer")
        if r.headers.get("X-Api-Key") != BAYI:
            return self._no(401, "API_KEY_INVALID")
        if path == "/options":
            return httpx.Response(200, json={"ok": True})
        if path == "/products":
            return httpx.Response(200, json={"ok": True, "product": {"sku": r.url.params["sku"], "stock": self.stock, "price": {"unitPrice": self.unit, "packagingFee": self.pack},
                                                                    "cargo": {"allowedCargoCompanies": ["PTT"], "kargoentCargoCompanies": self.companies}}})
        if path.startswith("/orders/"):
            o = self.orders.get(path.rsplit("/", 1)[1])
            return httpx.Response(200, json={"ok": True, "order": o}) if o else self._no(404, "ORDER_NOT_FOUND")
        assert path == "/orders" and set(b) <= {"items", "marketplace", "cargoIntegration", "cargoCompany", "cargoBarcode", "endCustomerName", "orderNote"}
        if old := self._once.get(k := r.headers["Idempotency-Key"]):
            return httpx.Response(200, json=old[1] | {"idempotentReplay": True})
        assert b["marketplace"] == "kargoent" and b["cargoIntegration"] == "basitkargo" and b["cargoCompany"] in self.companies
        if any(o["cargoBarcode"] == b["cargoBarcode"] for o in self.orders.values()):
            return self._no(409, "DUPLICATE_CARGO_BARCODE", existingOrderNo=next(n for n, o in self.orders.items() if o["cargoBarcode"] == b["cargoBarcode"]))
        assert b["cargoBarcode"] in self.labels
        total = round(self.unit * b["items"][0]["qty"] + self.pack, 2)
        if total > self.balance:
            return self._no(402, "INSUFFICIENT_BALANCE")
        self.balance -= total
        no = str(61020001 + len(self.orders))
        self.orders[no] = {"orderNo": no, "status": "paid", "statusLabel": "Ödendi", "total": total, **b}
        self._once[k] = (no, {"ok": True, "order": dict(self.orders[no])})
        return httpx.Response(201, json=self._once[k][1])

    def _cargo(self, r: httpx.Request, b: dict) -> httpx.Response:
        assert r.url.host == "basitkargo.com"
        path = r.url.path.removeprefix("/api")
        if r.headers.get("Authorization") != f"Bearer {KARGO}":
            return httpx.Response(401, text="Yetkisiz")
        if path == "/handlers":
            return httpx.Response(200, json=[{"name": "Aras Kargo", "code": "ARAS"}])
        if path == "/firm/address":
            return httpx.Response(200, json=[{"id": "adr-1", "name": "Depo", "city": "İstanbul", "town": "Kadıköy"}, {"id": "adr-2", "name": "Ofis", "city": "Samsun", "town": "Atakum"}])
        if path == "/v2/quotes":
            self.quoted = b["packages"][0]["weight"]
            fee = {"ARAS": 95.5, "SURAT": 88.0, "PTT": 70.0}
            return httpx.Response(200, json={"quotes": [{"handlerCode": c, "available": True, "price": {"total": fee[c]}} for c in b["handlerCodes"]]})
        if path == "/v2/order/barcode":
            if old := self._once.get(k := r.headers["Idempotency-Key"]):
                return httpx.Response(200, json=old[1]) if old[0] == json.dumps(b, sort_keys=True) else httpx.Response(422, text="Anahtar başka bir istekte kullanıldı")
            code = str(9000000001 + len(self.labels))
            self.labels[code] = {"id": f"BK-{code}", "barcode": code, "status": "READY_TO_SHIP", "shipmentInfo": {"handlerShipmentCode": None}, "priceInfo": {"totalCost": 88.0}, "istek": b}
            self._once[k] = (json.dumps(b, sort_keys=True), {x: v for x, v in self.labels[code].items() if x != "istek"})
            return httpx.Response(200, json=self._once[k][1])
        if r.method == "DELETE":
            self.labels[path.rsplit("/", 1)[1]]["status"] = "NEW"
            return httpx.Response(200)
        x = next(x for x in self.labels.values() if x["id"] == path.rsplit("/", 1)[1])
        return httpx.Response(200, json={k: v for k, v in x.items() if k != "istek"})
