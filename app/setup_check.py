"""Sunucuda kurulmamis ya da eski kalmis veritabani adimlari (yonetim ekrani, yalniz hesap sahibi).

Kurulmamis bir adimin ozelligi hata vermez, sessizce gizlenir (`errors.UndefinedFunction` yakalanir); boylece canliya
cikmis bir ozellik "kullanilamiyor" gorunur ve nedeni hicbir yerde yazmaz. Burasi db/migrations altindaki dosyalari
veritabanindaki tablo ve islevlerle karsilastirir: her islevin en son tanimi hangi dosyadaysa govdesi ondaki gibi olmalidir.
Yalniz veri yazan bir adim (hic islevi ve tablosu yoksa) buradan anlasilmaz.
"""
from __future__ import annotations

import re
from functools import lru_cache
from importlib.util import find_spec
from pathlib import Path

from psycopg import AsyncConnection

from app.config import get_settings
from app.meaning import model

DIR = Path(__file__).resolve().parents[1] / "db/migrations"
_FUNC = re.compile(r"CREATE\s+(?:OR\s+REPLACE\s+)?FUNCTION\s+core\.(\w+)\s*\(.*?\bAS\s+\$\$(.*?)\$\$", re.S | re.I)
_TABLE = re.compile(r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?core\.(\w+)", re.I)
_DROP = re.compile(r"DROP\s+(FUNCTION|TABLE)\s+(?:IF\s+EXISTS\s+)?core\.(\w+)", re.I)
_TITLE = re.compile(r"^--\s*\d+\s*[—:-]\s*(.+)$", re.M)


@lru_cache
def expected(folder: Path = DIR) -> tuple[dict[str, tuple[str, str]], dict[str, str], dict[str, str]]:
    """(islev -> (dosya, govde), tablo -> dosya, dosya -> ne yaptigi). Dosyalar adlarindaki sirayla okunur, sonraki oncekini ezer."""
    funcs: dict[str, tuple[str, str]] = {}
    tables: dict[str, str] = {}
    titles: dict[str, str] = {}
    for f in sorted(folder.glob("[0-9]*.sql")):
        text = f.read_text(encoding="utf-8")
        m = _TITLE.search(text)
        titles[f.name] = m.group(1).strip() if m else f.stem
        found = sorted([(m.start(), "drop", m) for m in _DROP.finditer(text)] + [(m.start(), "func", m) for m in _FUNC.finditer(text)]
                       + [(m.start(), "table", m) for m in _TABLE.finditer(text)], key=lambda x: x[0])
        for _, what, m in found:
            if what == "func":
                funcs[m.group(1)] = (f.name, m.group(2))
            elif what == "table":
                tables.setdefault(m.group(1), f.name)
            else:
                (funcs if m.group(1).upper() == "FUNCTION" else tables).pop(m.group(2), None)
    return funcs, tables, titles


async def missing(conn: AsyncConnection) -> list[dict]:
    """[{file, title, command}] calistirilmasi gereken dosyalar, sirasiyla; hepsi kuruluysa bos."""
    funcs, tables, titles = expected()
    cur = await conn.execute("SELECT p.proname, p.prosrc FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = 'core'")
    have: dict[str, set[str]] = {}
    for r in await cur.fetchall():
        have.setdefault(r["proname"], set()).add(_same(r["prosrc"]))
    cur = await conn.execute("SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'core'")
    rels = {r["relname"] for r in await cur.fetchall()}
    need = {f for name, (f, body) in funcs.items() if _same(body) not in have.get(name, ())} | {f for t, f in tables.items() if t not in rels}
    info = conn.info
    return [{"file": f, "title": titles[f],
             "command": f"sudo -u postgres psql -v ON_ERROR_STOP=1 -p {info.port} -d {info.dbname} -f db/migrations/{f}"} for f in sorted(need)]


def _same(body: str) -> str:
    return re.sub(r"\s+", " ", body).strip()


def switches() -> list[dict]:
    """Acilmamis ayarlar: hangi ozellik neden calismiyor. Deger gosterilmez, yalniz var mi yok mu."""
    s = get_settings()
    out = []
    if s.sms_provider == "none":
        out.append({"name": "N3_SMS_PROVIDER", "effect": "Telefonla kayıt ve giriş kapalı; üyelik isteyen her araç misafire kapalı kalır."})
    if s.llm_provider == "fake" or not s.deepseek_api_key:
        out.append({"name": "N3_DEEPSEEK_API_KEY", "effect": "Sohbet modelsiz çalışır: muadil, serbest soru ve metin yazma kullanılamaz."})
    if s.psp in ("off", "fake"):
        out.append({"name": "N3_PSP", "effect": "Kartla ödeme kapalı; kredi yüklenemez, üründe kartla satın alma çalışmaz."})
    if not model.ready():
        out.append({"name": "python -m app.meaning.model", "effect": "Anlam modeli inmemiş: aynı şeyi başka sözcükle yazan kayıtlar arama ve eşleşmede bulunmaz."})
    if find_spec("cryptography") is None:
        out.append({"name": "pip install -e .", "effect": "Şifreleme paketi kurulu değil: teslimat adresi alınamaz, tedarikçi bağlanamaz."})
    return out
