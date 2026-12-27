"""Tedarikcinin siparis hizmeti ve kargo barkodu veren hizmet (Anayasa 13.19 m).

Hangi hizmetin hangi dili konustugu veridir (db/seed/supply_services.json); burada yalniz o diller vardir. Anahtar ve alici
bilgisi kayda yazilmaz. Para dusuren her cagri tekrar anahtari tasir: cevap gelmezse ayni anahtarla yeniden sorulur,
ikinci siparis acilmaz."""
from __future__ import annotations

import json
import logging
from functools import lru_cache
from pathlib import Path

import httpx

log = logging.getLogger("n3.supply")
SEED = Path(__file__).resolve().parents[2] / "db/seed/supply_services.json"
_transport: httpx.AsyncBaseTransport | None = None          # denemeler icin


class GateError(Exception):
    """again: kendiliginden yeniden denenir. code: hizmetin hata kodu."""

    def __init__(self, text: str, code: str = "", again: bool = False, details: dict | None = None):
        super().__init__(text)
        self.code, self.again, self.details = code, again, details or {}


@lru_cache(maxsize=1)
def services() -> dict:
    return json.loads(SEED.read_text(encoding="utf-8"))


def company(code: str) -> str:
    return services()["companies"].get(code, code.capitalize())


class _Gate:
    def __init__(self, key: str, spec: dict):
        self.name, self._base, self._key, self.spec = spec["label"], spec["base"], key, spec

    def _head(self) -> dict:
        raise NotImplementedError

    def _fail(self, r: httpx.Response) -> GateError:
        raise NotImplementedError

    async def _call(self, method: str, path: str, *, body: dict | None = None, params: dict | None = None, once: str | None = None, timeout: float = 30.0):
        head = self._head() | ({"Idempotency-Key": once} if once else {})
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=10), follow_redirects=False, transport=_transport) as c:
                r = await c.request(method, self._base + path, json=body, params=params, headers=head)
        except httpx.HTTPError as e:
            raise GateError(f"{self.name} şu an cevap vermiyor.", type(e).__name__, again=True) from e
        if r.status_code == 429 or r.status_code >= 500:
            raise GateError(f"{self.name} şu an yoğun.", str(r.status_code), again=True)
        if not r.is_success:
            raise self._fail(r)
        if not r.content:
            return {}
        try:
            return r.json()
        except ValueError as e:
            raise GateError(f"{self.name} anlaşılmayan bir cevap verdi.", "json", again=True) from e


class DealerV1(_Gate):
    """Bayi siparis hizmeti: X-Api-Key basligi, urun sorgusu, kargo barkoduyla siparis, durum."""
    SAID = {"API_KEY_INVALID": "{0} anahtarı geçersiz. Panelden yeni anahtar alıp yeniden bağla.", "API_KEY_MISSING": "{0} anahtarı geçersiz. Panelden yeni anahtar alıp yeniden bağla.",
            "API_DISABLED": "{0} hesabında API ile sipariş kapalı. Açılmasını onlardan iste.", "ACCOUNT_INACTIVE": "{0} hesabın aktif değil.",
            "INSUFFICIENT_BALANCE": "{0} bakiyen bu siparişe yetmiyor. Bakiye yükleyip yeniden dene.", "PRODUCT_NOT_FOUND": "Bu ürün {0} tarafında satışta değil.",
            "OUT_OF_STOCK": "Ürünün {0} stoğu yetmiyor.", "PRODUCT_NOT_ORDERABLE": "Bu ürün {0} tarafında şu an sipariş edilemiyor.",
            "ADDRESS_REQUIRED": "{0} panelinde Adreslerim bölümünde şehri dolu bir adres olmalı."}

    def _head(self) -> dict:
        return {"X-Api-Key": self._key}

    def _fail(self, r: httpx.Response) -> GateError:
        try:
            e = r.json()["error"]
            code, said, details = str(e.get("code") or r.status_code), " ".join(str(e.get("message") or "").split())[:200], e.get("details")
        except (ValueError, KeyError, TypeError, AttributeError):
            code, said, details = str(r.status_code), "", None
        text = self.SAID.get(code)
        return GateError(text.format(self.name) if text else f"{self.name} siparişi kabul etmedi: {said or code}", code, code == "REQUEST_IN_PROGRESS", details if isinstance(details, dict) else None)

    async def ready(self) -> None:
        await self._call("GET", "/options")

    async def product(self, sku: str) -> dict:
        """unit, pack: KDV dahil TL; companies: kargo hizmetiyle gonderilebilecek firmalar."""
        p = (await self._call("GET", "/products", params={"sku": sku}))["product"]
        return {"sku": p["sku"], "stock": int(p["stock"]), "unit": float(p["price"]["unitPrice"]), "pack": float(p["price"].get("packagingFee") or 0),
                "companies": [str(c).upper() for c in p["cargo"].get("kargoentCargoCompanies") or []]}

    async def order(self, *, sku: str, qty: int, barcode: str, company: str, cargo: str, name: str, note: str, once: str) -> dict:
        body = {"items": [{"sku": sku, "qty": qty}], "marketplace": "kargoent", "cargoIntegration": self.spec["cargo"][cargo], "cargoCompany": company,
                "cargoBarcode": barcode, "endCustomerName": name[:200], **({"orderNote": note[:200]} if note else {})}
        try:
            o = (await self._call("POST", "/orders", body=body, once=once, timeout=60.0))["order"]
        except GateError as e:
            if e.code != "DUPLICATE_CARGO_BARCODE" or not e.details.get("existingOrderNo"):
                raise
            return await self.status(str(e.details["existingOrderNo"]))          # siparis onceki denemede acilmis
        return self._order(o)

    async def status(self, no: str) -> dict:
        return self._order((await self._call("GET", f"/orders/{no}"))["order"])

    @staticmethod
    def _order(o: dict) -> dict:
        state = {"shipped": "shipped", "cancelled": "cancelled", "refunded": "cancelled", "cargo_barcode_error": "barcode"}.get(o.get("status"), "open")
        return {"no": str(o["orderNo"]), "state": state, "label": str(o.get("statusLabel") or "")[:60], "total": float(o.get("total") or 0)}


class BasitKargoV2(_Gate):
    """Kargo hizmeti: Bearer anahtari, adrese gore ucret, tek cagride barkod, iptal, takip."""
    MOVING = {"SHIPPED": "shipped", "OUT_FOR_DELIVERY": "shipped", "DELAYED": "shipped", "DELIVERED": "delivered", "RETURNING": "back", "RETURNED": "back", "LOST": "lost"}

    def _head(self) -> dict:
        return {"Authorization": f"Bearer {self._key}"}

    def _fail(self, r: httpx.Response) -> GateError:
        said = r.text.strip()
        try:
            j = r.json()
            said = str(j.get("message") or j.get("error") or "") if isinstance(j, dict) else str(j)
        except ValueError:
            pass
        if r.status_code in (401, 403):
            return GateError(f"{self.name} anahtarı geçersiz. Yeni anahtar alıp yeniden bağla.", str(r.status_code))
        said = " ".join(said.split())[:200] if "<" not in said else ""
        return GateError(f"{self.name} kargo kodu vermedi: {said or r.status_code}", str(r.status_code), r.status_code == 409)

    async def ready(self) -> None:
        await self._call("GET", "/handlers")

    async def senders(self) -> list[dict]:
        r = await self._call("GET", "/firm/address")
        return [{"id": str(a["id"]), "name": " · ".join(filter(None, (a.get("name"), a.get("town"), a.get("city"))))[:120]} for a in (r if isinstance(r, list) else [])]

    @staticmethod
    def _box(desi: int) -> list[dict]:
        side = round((desi * 3000) ** (1 / 3), 1)
        return [{"height": side, "width": side, "depth": side, "weight": desi}]

    async def quote(self, *, city: str, town: str, desi: int, sender: str | None, companies: list[str]) -> list[dict]:
        """Ucuzdan pahaliya: firma (tedarikcinin koduyla) ve KDV dahil ucret."""
        known = {v: k for k, v in self.spec["companies"].items() if k in companies}
        if not known:
            return []
        r = await self._call("POST", "/v2/quotes", body={"recipient": {"city": city, "town": town}, "packages": self._box(desi), "handlerCodes": list(known),
                                                         **({"sender": {"addressId": sender}} if sender else {})})
        out = [{"company": known[q["handlerCode"]], "fee": float(q["price"]["total"])} for q in r.get("quotes") or [] if q.get("available") and q.get("price") and q.get("handlerCode") in known]
        return sorted(out, key=lambda q: q["fee"])

    async def label(self, *, company: str, title: str, ref: str, qty: int, desi: int, sender: str | None, to: dict, once: str) -> dict:
        r = await self._call("POST", "/v2/order/barcode", once=once, timeout=90.0, body={
            "handlerCode": self.spec["companies"][company], "type": "OUTGOING", "content": {"name": title[:100], "code": ref, "items": [{"name": title[:100], "code": ref, "quantity": qty}], "packages": self._box(desi)},
            "client": to, **({"addressId": sender} if sender else {})})
        if not r.get("barcode"):
            raise GateError(f"{self.name} barkod vermedi.", "barcode", again=True)
        return {"id": str(r["id"]), "barcode": str(r["barcode"]), "fee": float((r.get("priceInfo") or {}).get("totalCost") or 0) or None}

    async def cancel(self, barcode: str) -> None:
        await self._call("DELETE", f"/order/barcode/{barcode}")

    async def track(self, ref: str) -> dict:
        r = await self._call("GET", f"/v2/order/{ref}")
        return {"state": self.MOVING.get(r.get("status"), "open"), "no": (r.get("shipmentInfo") or {}).get("handlerShipmentCode")}


_APIS = {"dealer_v1": DealerV1, "basitkargo_v2": BasitKargoV2}


def open_gate(kind: str, service: str, key: str) -> _Gate:
    """kind: suppliers | cargo."""
    spec = services()[kind][service]
    return _APIS[spec["api"]](key, spec)


def own_codes(host: str | None) -> bool:
    """Tedarikci dosyasindaki barkodun kendi ic kodu oldugunu soyledi: denetim hanesi tutsa da barkod sayilmaz (13.19 k)."""
    return bool(services()["suppliers"].get(supplier_for(host) or "", {}).get("own_codes"))


def supplier_for(host: str | None) -> str | None:
    """Katalogun sitesinden tedarikcinin siparis hizmeti."""
    h = (host or "").lower()
    return next((k for k, s in services()["suppliers"].items() if any(h == x or h.endswith("." + x) for x in s["hosts"])), None)
