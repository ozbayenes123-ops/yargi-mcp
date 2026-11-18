# -*- coding: utf-8 -*-
"""Denetim 2026-11-19 regresyon testleri.

A: null tarihli kayıt sayfayı düşürmez
B: 429 gövdesi "boş sonuç" gibi görünmez + bir kez otomatik retry
C: tırnaklı sorguda AND koruması çalışır
D: iki etiketsiz karar no doğru ayrışır
G: aynı künye tekilleştirilir
H: ictihat_getir gövde sayfalama
I: mevzuat içi arama yazım varyantı + madde/sayfa konumu
"""
import asyncio
from types import SimpleNamespace

import mcp_server_main as m
from bedesten_mcp_module.models import BedestenSearchResponse
from bedesten_mcp_module.query_parser import (
    parse_search_query,
    _looks_like_boolean_query,
    _apply_and_semantics,
)
from mevzuat_mcp_module.client import MevzuatApiClient


def _tool_fn(tool):
    """FastMCP dekoratörü FunctionTool döndürürse alttaki fonksiyonu al."""
    return getattr(tool, "fn", tool)


# --- A: null tarih ---------------------------------------------------------

def test_null_tarihli_kayit_sayfayi_dusurmez():
    payload = {
        "data": {
            "emsalKararList": [
                {"documentId": "1", "itemType": None, "birimAdi": None,
                 "kararTarihi": None, "kararTarihiStr": None},
                {"documentId": "2", "kararTarihi": "2026-01-01T00:00:00.000Z",
                 "kararTarihiStr": "01.01.2026"},
            ],
            "total": 2,
            "start": 0,
        },
        "metadata": {},
    }
    resp = BedestenSearchResponse.model_validate(payload)
    assert resp.data is not None
    assert len(resp.data.emsalKararList) == 2
    assert resp.data.emsalKararList[0].kararTarihi is None


def test_eksik_ust_alanlar_default_deger_alir():
    resp = BedestenSearchResponse.model_validate({"data": {"emsalKararList": []}})
    assert resp.data is not None
    assert resp.data.total == 0
    assert resp.data.start == 0
    assert resp.metadata == {}


# --- B: 429 gövdesi + retry ------------------------------------------------

def test_rate_limit_govdesi_sonuc_gibi_gorunmez():
    body = m._rate_limit_body(4.0, requested_page=1)
    assert body["results_valid"] is False
    assert body["status"] == "rate_limited"
    assert body["status_code"] == 429
    assert body["retry_after_s"] == 4.0
    assert "decisions" not in body
    assert "total_records" not in body
    assert "betaspacestudio" not in body["message"]


class _LimitedClient:
    def __init__(self):
        self.calls = 0

    async def search_documents_multi(self, requests):
        self.calls += 1
        raise m.BedestenRateLimited(retry_after=0.01)


class _FlakyClient:
    def __init__(self):
        self.calls = 0

    async def search_documents_multi(self, requests):
        self.calls += 1
        if self.calls == 1:
            raise m.BedestenRateLimited(retry_after=0.01)
        return [SimpleNamespace(data=SimpleNamespace(emsalKararList=[], total=0))]


def test_rate_limit_bir_kez_otomatik_retry_sonra_hata(monkeypatch):
    client = _LimitedClient()
    monkeypatch.setattr(m, "bedesten_client_instance", client)
    res = asyncio.run(m._run_ictihat_arama("tehdit hakaret"))
    assert client.calls == 2  # bir otomatik tekrar
    assert res["status"] == "rate_limited"
    assert res["results_valid"] is False
    assert "decisions" not in res


def test_rate_limit_sonrasi_basarili_retry(monkeypatch):
    client = _FlakyClient()
    monkeypatch.setattr(m, "bedesten_client_instance", client)
    res = asyncio.run(m._run_ictihat_arama("tehdit hakaret"))
    assert client.calls == 2
    assert res["status"] == "ok"
    assert res["results_valid"] is True


# --- C: tırnak + AND -------------------------------------------------------

def test_tirnak_boolean_sayilmaz():
    assert not _looks_like_boolean_query('"muvazaa"')
    assert _looks_like_boolean_query("muvazaa AND tapu")
    assert _looks_like_boolean_query("+muvazaa tapu")


def test_tirnakli_cok_kelimeli_sorgu_and_korumasi_alir():
    q = parse_search_query('"tehdit" "hakaret" gerçek içtima birlikte işlenmesi')
    assert q.phrase == '"tehdit" "hakaret" +gerçek +içtima +birlikte +işlenmesi'
    assert any("AND semantiği" in d for d in q.detections)


def test_apply_and_semantics_tirnakli_obekleri_korur():
    assert _apply_and_semantics('"a b" c d') == '"a b" +c +d'
    assert _apply_and_semantics("a b") == "a b"
    assert _apply_and_semantics("+a +b +c") == "+a +b +c"
    assert _apply_and_semantics("a AND b c") == "a AND b c"  # boolean'a dokunma


# --- D: etiketsiz çift numara ----------------------------------------------

def test_iki_etiketsiz_numara_esas_ve_karar_olur():
    q = parse_search_query("2017/19084 2017/28185")
    assert q.esas_no == "2017/19084"
    assert q.karar_no == "2017/28185"
    assert q.phrase == '"2017/19084" "2017/28185"'


def test_etiketli_numara_hala_calisir():
    q = parse_search_query("E.2017/19084 K.2017/28185")
    assert q.esas_no == "2017/19084"
    assert q.karar_no == "2017/28185"


# --- G: tekilleştirme ------------------------------------------------------

def test_dedupe_ayni_kunye_birlestirilir():
    rows = [
        {"documentId": "a", "esasNo": "2020/1", "kararNo": "2021/2", "birimAdi": "4. Ceza Dairesi"},
        {"documentId": "b", "esasNo": "2020/1", "kararNo": "2021/2", "birimAdi": "4. Ceza Dairesi"},
    ]
    out = m._dedupe_decisions(rows)
    assert len(out) == 1
    assert out[0]["docIds"] == ["a", "b"]


def test_dedupe_kunye_yil_siradan_turetilir():
    rows = [{
        "documentId": "a", "esasNo": None, "kararNo": None,
        "esasNoYil": 2020, "esasNoSira": 1, "kararNoYil": 2021, "kararNoSira": 2,
        "birimAdi": "4. Ceza Dairesi",
    }]
    out = m._dedupe_decisions(rows)
    assert out[0]["esasNo"] == "2020/1"
    assert out[0]["kararNo"] == "2021/2"


def test_normalize_hukum_ozeti_tasir():
    entry = SimpleNamespace(model_dump=lambda: {"kesinlesmeDurumu": "  TEHDİT VE HAKARET  "})
    row = m._normalize_decision_row(entry)
    assert row["hukum_ozeti"] == "TEHDİT VE HAKARET"


# --- H: gövde sayfalama ----------------------------------------------------

class _DocClient:
    def __init__(self, text):
        self._text = text

    async def get_document_as_markdown(self, doc_id):
        return SimpleNamespace(
            documentId=doc_id,
            source_url=f"https://mevzuat.adalet.gov.tr/ictihat/{doc_id}",
            mime_type="text/html",
            markdown_content=self._text,
            results_valid=True,
        )


def test_ictihat_getir_govde_sayfalama(monkeypatch):
    text = ("Başlık\n" + "a" * 30000 + "\nIII. GEREKÇE\nkarar gerekçesi\nIV. KARAR\nhüküm fıkrası")
    monkeypatch.setattr(m, "bedesten_client_instance", _DocClient(text))
    fn = _tool_fn(m.ictihat_getir)
    res = asyncio.run(fn(documentId="d-1", ozet_uzunlugu=600, max_chars=10000, sayfa=1, bolum="tumu"))
    assert res["toplam_karakter"] == len(text)
    assert res["toplam_sayfa"] >= 3
    assert len(res["markdown_content"]) <= 10000
    assert res["devami"] and "sayfa=2" in res["devami"]
    res2 = asyncio.run(fn(documentId="d-1", ozet_uzunlugu=600, max_chars=10000, sayfa=2, bolum="tumu"))
    assert res2["sayfa"] == 2
    assert res2["markdown_content"] != res["markdown_content"]


def test_ictihat_getir_bolum_secimi(monkeypatch):
    text = "I. SÜREÇ\nsüreç\nII. GEREKÇE\ngerekçe metni\nIII. KARAR\nhüküm fıkrası"
    monkeypatch.setattr(m, "bedesten_client_instance", _DocClient(text))
    fn = _tool_fn(m.ictihat_getir)
    res = asyncio.run(fn(documentId="d-2", ozet_uzunlugu=600, max_chars=20000, sayfa=1, bolum="hukum"))
    assert "hüküm fıkrası" in res["markdown_content"]
    assert "gerekçe metni" not in res["markdown_content"]


# --- I: mevzuat içi arama --------------------------------------------------

def test_tr_fold_ve_flatten():
    assert MevzuatApiClient._tr_fold("ÖN ÖDEME") == "ön ödeme"
    flat, pos = MevzuatApiClient._flatten_with_map("a\r\nb   c")
    assert flat == "a b c"
    assert len(pos) == len(flat)


def test_mevzuat_icinde_ara_yazim_varyanti_ve_madde(monkeypatch):
    client = MevzuatApiClient()
    html = (
        "<html><head><title>TCK</title></head><body>"
        "<p>Madde 74- (1) Genel af.</p>"
        "<p>Madde 75- (1) Önödeme hükümleri burada düzenlenmiştir.</p>"
        "</body></html>"
    )

    async def fake_content(mevzuat_id):
        return html

    monkeypatch.setattr(client, "get_mevzuat_content", fake_content)
    res = asyncio.run(client.search_within_mevzuat("x", "ön ödeme", 5))
    assert res.match_count >= 1
    assert res.eslesmeler[0]["madde_no"] == "75"
    assert res.eslesmeler[0]["sayfa_no"] >= 1
    assert "önödeme" in res.eslesmeler[0]["eslesen_yazim"]


def test_get_mevzuat_markdown_madde_no_sayfayi_bulur(monkeypatch):
    client = MevzuatApiClient()
    body = ("x" * 12000) + " Madde 253- (1) Uzlaştırma hükümleri."
    html = f"<html><head><title>CMK</title></head><body><p>{body}</p></body></html>"

    async def fake_content(mevzuat_id):
        return html

    monkeypatch.setattr(client, "get_mevzuat_content", fake_content)
    res = asyncio.run(client.get_mevzuat_markdown("x", 1, madde_no="253"))
    assert res.current_page >= 2
    assert res.madde_no == "253"
    assert "253" in (res.markdown_chunk or "")
