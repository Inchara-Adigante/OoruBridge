"""The storefront is served by the API, and every text exists in both English and Kannada."""
import json
from pathlib import Path

from oorubridge.db import JOURNEY

STATIC = Path(__file__).resolve().parents[1] / "oorubridge" / "static"
I18N = json.loads((STATIC / "i18n.json").read_text())


def test_storefront_is_served_next_to_the_api(client):
    page = client.get("/")
    assert page.status_code == 200 and "text/html" in page.headers["content-type"]
    assert 'id="grid"' in page.text and 'src="app.js"' in page.text
    for asset in ("app.js", "styles.css", "i18n.json"):
        assert client.get(f"/{asset}").status_code == 200
    assert client.get("/health").json() == {"status": "ok"}          # API routes still win


def test_every_text_is_translated():
    assert set(I18N["en"]) == set(I18N["kn"])
    assert all(I18N["kn"][k].strip() for k in I18N["kn"])
    for group in ("categories", "statuses", "cities"):
        assert set(I18N[group]["en"]) == set(I18N[group]["kn"])


def test_kannada_text_is_actually_kannada():
    kannada = lambda s: any("ಀ" <= ch <= "೿" for ch in s)    # noqa: E731  (Kannada Unicode block)
    untranslated = [k for k, v in I18N["kn"].items() if k != "language" and not kannada(v)]
    assert untranslated == []


def test_every_order_status_and_category_has_a_label(client):
    assert set(JOURNEY) | {"cancelled"} == set(I18N["statuses"]["en"])
    categories = {p["category"] for p in client.get("/products").json()}
    assert categories <= set(I18N["categories"]["en"])


def test_placeholders_match_between_languages():
    import re
    for key, en in I18N["en"].items():
        assert set(re.findall(r"\{(\w+)\}", en)) == set(re.findall(r"\{(\w+)\}", I18N["kn"][key])), key
