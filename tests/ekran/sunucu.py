"""Ekran denemelerinin sunucusu: uygulamanin kendisi; tedarikci siparis hizmeti ve kargo hizmeti taklittir, disari istek gitmez."""
from app.main import app  # noqa: F401
from app.supply import gates
from tests.sahte_hizmet import Hizmet

gates._transport = Hizmet().transport()
