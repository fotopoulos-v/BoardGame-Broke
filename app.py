import streamlit as st
import importlib
import sys
import os
import base64
import glob
import json
import threading
import unicodedata
import uuid
import urllib.error
import urllib.request
from io import BytesIO
from datetime import datetime
from xml.sax.saxutils import escape
# os.system("playwright install chromium")

# ── Page config (must be first Streamlit call) ──────────────────────────────
st.set_page_config(
    page_title="BoardGame Broke",
    page_icon="./assets/images/Broke_logo_down.png",
    layout="wide"
)

# ── Import scraping module ───────────────────────────────────────────────────
import importlib.util, pathlib

_mod_path = pathlib.Path(__file__).parent / "BoardGame-Broke.py"


@st.cache_resource(show_spinner=False, max_entries=1)
def _load_scraper(modified_at):
    """Load the scraper once, so all visitors share its rate limiter and store
    checks. *modified_at* makes a deployed change load the new code."""
    spec = importlib.util.spec_from_file_location("boardgame_broke", _mod_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_mod = _load_scraper(_mod_path.stat().st_mtime)

from click_tracking import add_utm, build_redirect_url, summarize_store_results

# ── Anonymous usage analytics (local JSONL, no third-party) ─────────────────
USAGE_LOG_PATH = pathlib.Path(__file__).parent / "data" / "usage_events.jsonl"
_USAGE_LOG_LOCK = threading.Lock()


def _read_secret(key, default=""):
    try:
        if key in st.secrets:
            return str(st.secrets[key]).strip()
        analytics_cfg = st.secrets.get("analytics", {})
        if isinstance(analytics_cfg, dict) and key in analytics_cfg:
            return str(analytics_cfg[key]).strip()
    except Exception:
        pass
    return str(os.getenv(key, default)).strip()


def _get_supabase_config():
    url = _read_secret("SUPABASE_URL")
    key = _read_secret("SUPABASE_SERVICE_ROLE_KEY")
    table = _read_secret("SUPABASE_EVENTS_TABLE", "usage_events") or "usage_events"
    if not url or not key:
        return None
    return {
        "url": url.rstrip("/"),
        "key": key,
        "table": table,
    }


def _append_local_usage_event(event):
    USAGE_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(event, ensure_ascii=False)
    with _USAGE_LOG_LOCK:
        with open(USAGE_LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")


def _send_usage_event_to_supabase(event, config):
    endpoint = f"{config['url']}/rest/v1/{config['table']}"
    payload = {
        "timestamp_utc": event.get("timestamp_utc"),
        "event": event.get("event"),
        "session_id": event.get("session_id"),
        "query": event.get("query"),
        "payload": event,
    }
    req = urllib.request.Request(
        endpoint,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "apikey": config["key"],
            "Authorization": f"Bearer {config['key']}",
            "Content-Type": "application/json",
            "Prefer": "return=minimal",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=2.5):
        return True


def log_usage_event(event_type, **payload):
    """Log a lightweight analytics event to Supabase with local fallback."""
    if os.getenv("BGB_USAGE_LOGGING", "1").strip().lower() in {"0", "false", "no", "off"}:
        return

    try:
        session_id = st.session_state.get("anon_session_id", "unknown")
        event = {
            "timestamp_utc": datetime.utcnow().isoformat(timespec="seconds") + "Z",
            "event": str(event_type),
            "session_id": str(session_id),
        }
        if st.session_state.get("internal_traffic"):
            event["internal"] = True
        event.update(payload)

        supabase_cfg = _get_supabase_config()
        if supabase_cfg:
            _send_usage_event_to_supabase(event, supabase_cfg)
        elif os.getenv("BGB_USAGE_LOCAL_FALLBACK", "1").strip().lower() not in {"0", "false", "no", "off"}:
            _append_local_usage_event(event)
    except Exception:
        # Fallback to local storage if Supabase isn't configured/reachable.
        try:
            if os.getenv("BGB_USAGE_LOCAL_FALLBACK", "1").strip().lower() not in {"0", "false", "no", "off"}:
                _append_local_usage_event(event)
        except Exception:
            # Analytics must never break app behavior.
            pass


# ── Outbound click tracking ──────────────────────────────────────────────────
# Without both settings, links stay direct to the store and clicks go uncounted.
CLICK_REDIRECT_URL = _read_secret("CLICK_REDIRECT_URL")
CLICK_SIGNING_SECRET = _read_secret("CLICK_SIGNING_SECRET")


def build_store_link(item, section, position, click_context, source):
    """Return the link for a result row, tracked when tracking is configured."""
    target_url = add_utm(item.get("url", ""))
    if not (target_url and CLICK_REDIRECT_URL and CLICK_SIGNING_SECRET):
        return target_url

    details = {
        "session_id": st.session_state.get("anon_session_id", "unknown"),
        "search_id": click_context.get("search_id"),
        "query": click_context.get("query"),
        "store": item.get("store"),
        "game": item.get("name"),
        "price": item.get("price"),
        "position": position,
        "section": section,
        "in_stock": bool(item.get("in_stock")),
        "is_cheapest": (
            section == "exact"
            and bool(item.get("in_stock"))
            and _mod.price_sort_value(item.get("price")) == click_context.get("cheapest_price")
        ),
        "source": source,
    }
    if st.session_state.get("internal_traffic"):
        details["internal"] = True
    return build_redirect_url(CLICK_REDIRECT_URL, CLICK_SIGNING_SECRET, target_url, details)


# ── Store list (mirrors the search URLs used further down) ───────────────────
_ALL_STORES = [
    {"name": "Ozon.gr",          "url": "https://www.ozon.gr"},
    {"name": "Meeple On Board",  "url": "https://meepleonboard.gr"},
    {"name": "The Game Rules",   "url": "https://www.thegamerules.com"},
    {"name": "Fantasy Shop",     "url": "https://www.fantasy-shop.gr"},
    {"name": "Boards of Madness","url": "https://boardsofmadness.com"},
    {"name": "Nerdom",           "url": "https://www.nerdom.gr"},
    {"name": "eFantasy",         "url": "https://www.efantasy.gr"},
    {"name": "Mystery Bay",      "url": "https://www.mystery-bay.com"},
    {"name": "Meeple Planet",    "url": "https://meeple-planet.com"},
    {"name": "epitrapez.io",     "url": "https://epitrapez.io"},
    {"name": "No Label X",       "url": "https://www.skroutz.gr/c/259/epitrapezia/shop/7101/No-Label-X.html"},
    {"name": "SoHotTCG",         "url": "https://www.skroutz.gr/c/259/epitrapezia/shop/27427/SoHotTCG.html"},
    {"name": "RollnPlay",        "url": "https://rollnplay.gr"},
    {"name": "PlayceShop",       "url": "https://shop.playce.gr"},
    {"name": "Politeia",         "url": "https://www.politeianet.gr/el/categories/thema-epitrapezia-paixnidia"},
    {"name": "Crystal Lotus",    "url": "https://crystallotus.eu/collections/tabletop-games"},
    {"name": "Kaissa",           "url": "https://kaissagames.com/"},
    {"name": "Tech City",        "url": "https://www.skroutz.gr/c/259/epitrapezia/shop/23412/Tech-City.html"},
    {"name": "Game Theory",      "url": "https://www.skroutz.gr/c/259/epitrapezia/shop/23636/Game-Theory.html"},
    {"name": "Gaming Galaxy",    "url": "https://ggalaxy.gr/paichnidia-me-kartes-kai-epitrapezia.html"},
    {"name": "The Dragonphoenix Inn", "url": "https://innkeeper.gr/product-category/board-games/"},
    {"name": "Lex Hobby Store",  "url": "https://www.skroutz.gr/c/259/epitrapezia/shop/29102/Lex-Hobby-Store.html"},
    {"name": "GenX",             "url": "https://www.skroutz.gr/c/259/epitrapezia/shop/27812/GenX-Gaming-Store.html"},
    {"name": "The Bunker",       "url": "https://www.skroutz.gr/c/259/epitrapezia/shop/20233/The-Bunker.html"},
    {"name": "Public",           "url": "https://www.public.gr/cat/kids-and-toys/board-games/des-ta-ola"},
    {"name": "VP shop",          "url": "https://shop.vpsaga.com/"},
    {"name": "kiddylab",         "url": "https://www.kiddylab.gr/product-category/paixnidia-gia-paidia/epitrapezia-paixnidia/"},
    {"name": "Avalon Games",     "url": "https://avalongames.gr/epitrapezia-paixnidia/"},
    {"name": "Fantasy Gate",     "url": "https://www.fantasygate.gr/search/result"},
    {"name": "Cosmic Realms",    "url": "https://www.cosmicrealms.gr/collections/board-games"},
    {"name": "Roll 'n' Trade",   "url": "https://rollntrade.com/product-category/board-games/"},
    {"name": "Hobby Planet",     "url": "https://www.skroutz.gr/c/259/epitrapezia/shop/22418/Hobbyplanet.html"},
    {"name": "Perfect Toys",     "url": "https://www.perfectoys.gr/oikogeneiaka-epitrapezia-1"},
    {"name": "My Friends Games", "url": "https://myfriendsgames.com/"},
    {"name": "One More Game",    "url": "https://onemoregame.gr/el/category/epitrapezia-paichnidia"},
    {"name": "Miniature Games",  "url": "https://www.miniaturegames.gr/Board-Games"},
    {"name": "Playhouse",        "url": "https://playhousegames.eu/product-category/board-games/"},
    {"name": "SD Boardgames",    "url": "https://www.sdboardgames.com/"},
    {"name": "Dragons Eye Store", "url": "https://www.skroutz.gr/c/259/epitrapezia/shop/12298/Dragons-Eye-Store.html"}
    ]

# Stores left out of the app for now, with their code kept. No Label X had no board
# games on Skroutz on 3 December 2026, so each search spent a credit on nothing.
# VP shop's whole site answered 503 to everyone on 4 December 2026.
PAUSED_STORES = {"No Label X", "VP shop"}
STORE_LIST = [s for s in _ALL_STORES if s["name"] not in PAUSED_STORES]


# Block for hiding Error messages in the UI
st.markdown("""
<style>
/* Hide Streamlit widget warning messages */
.stAlert, [data-testid="stAlert"] {
    display: none !important;
}
/* Alternative: more specific targeting if the above doesn't work */
div[data-testid="stAlert"] {
    display: none !important;
}
</style>
""", unsafe_allow_html=True)



# ── Global CSS / Theme ───────────────────────────────────────────────────────
st.markdown("""
<style>
/* ── Base & background ── */
html, body, [data-testid="stAppViewContainer"], [data-testid="stApp"] {
    background-color: #240E0B !important;
    color: #FCF2D9 !important;
}

/* ── Main content area ── */
[data-testid="stMain"], .main .block-container {
    background-color: #240E0B !important;
    color: #FCF2D9 !important;
}

/* ── Sidebar ── */
[data-testid="stSidebar"], [data-testid="stSidebarContent"] {
    background-color: #1C2733 !important;
}
[data-testid="stSidebar"] * {
    color: #FCF2D9 !important;
}

/* ── All text ── */
p, span, label, div, h1, h2, h3, h4, h5, h6, li, td, th {
    color: #FCF2D9 !important;
}

/* ── Input fields ── */
[data-testid="stTextInput"] input {
    background-color: #3A1A16 !important;
    color: #FCF2D9 !important;
    border: 1px solid #7A4A40 !important;
    border-radius: 6px !important;
}
[data-testid="stTextInput"] input:focus {
    border-color: #C8703A !important;
    box-shadow: 0 0 0 2px rgba(200,112,58,0.3) !important;
}
[data-testid="stTextInput"] label {
    color: #FCF2D9 !important;
    font-weight: 600 !important;
}

/* ── Caption / helper text ── */
[data-testid="stCaptionContainer"] p,
.stCaption p {
    color: #B8A898 !important;
    font-size: 13px !important;
}

/* ── Metric widgets ── */
[data-testid="stMetric"] {
    background-color: #3A1A16 !important;
    border: 1px solid #5A2A20 !important;
    border-radius: 10px !important;
    padding: 12px 16px !important;
}
[data-testid="stMetricValue"] {
    color: #F0C060 !important;
    font-size: 1.6rem !important;
}
[data-testid="stMetricLabel"] {
    color: #B8A898 !important;
}

/* ── Shared main button sizing ── */
.search-btn > button,
.reset-btn > button,
.stores-btn > button {
    border-radius: 8px !important;
    font-size: 15px !important;
    padding: 10px 16px !important;
    transition: all 0.25s ease !important;
    height: 44px !important;
    white-space: nowrap !important;
    box-sizing: border-box !important;
    margin: 0 !important;
}

/* ── Select / Deselect All buttons ── */
.selectall-btn > button,
.deselectall-btn > button {
    border-radius: 8px !important;
    font-size: 14px !important;
    padding: 8px 14px !important;
    transition: all 0.25s ease !important;
    height: 40px !important;
    white-space: nowrap !important;
    box-sizing: border-box !important;
    margin: 0 !important;
    background-color: #1A2A3A !important;
    color: #B8D0F0 !important;
    border: 1px solid #2A4A6A !important;
    font-weight: 600 !important;
}
.selectall-btn > button:hover,
.deselectall-btn > button:hover {
    background-color: #243A5A !important;
    transform: scale(1.03) !important;
}

/* ── Search button ── */
.search-btn > button {
    background-color: #C8703A !important;
    color: #FFFFFF !important;
    border: none !important;
    font-weight: 700 !important;
}
.search-btn > button:hover {
    background-color: #E08040 !important;
    transform: scale(1.03) !important;
    box-shadow: 0 4px 12px rgba(200,112,58,0.45) !important;
}

/* ── Reset button ── */
.reset-btn > button {
    background-color: #4A3030 !important;
    color: #D0B8A8 !important;
    border: 1px solid #6A4040 !important;
    font-weight: 600 !important;
}
.reset-btn > button:hover {
    background-color: #5A3838 !important;
    transform: scale(1.03) !important;
}

/* ── Stores button ── */
.stores-btn > button {
    background-color: #1A2A5A !important;
    color: #A0C0F0 !important;
    border: 1px solid #2A4A8A !important;
    font-weight: 600 !important;
}
.stores-btn > button:hover {
    background-color: #243A7A !important;
    transform: scale(1.03) !important;
}

/* ── Copy button ── */
.copy-btn > button {
    background-color: #1A3A2A !important;
    color: #A0D8B0 !important;
    border: 1px solid #2A6A4A !important;
    border-radius: 6px !important;
    font-size: 13px !important;
    padding: 6px 18px !important;
    transition: all 0.2s ease !important;
}
.copy-btn > button:hover {
    background-color: #224A34 !important;
    transform: scale(1.02) !important;
}

/* ── Info / spinner boxes ── */
[data-testid="stInfo"] {
    background-color: #1A2A3A !important;
    border-left: 4px solid #3A7ABD !important;
    color: #B8D0F0 !important;
    border-radius: 6px !important;
}
[data-testid="stInfo"] p {
    color: #B8D0F0 !important;
}

/* ── Section headers ── */
.section-header {
    font-size: 1.3rem;
    font-weight: 700;
    color: #F0C060 !important;
    margin-top: 24px;
    margin-bottom: 8px;
    border-bottom: 2px solid #5A2A20;
    padding-bottom: 6px;
}

/* ── HTML result table ── */
.result-table {
    width: 100%;
    border-collapse: collapse;
    font-size: 14px;
    margin-top: 8px;
}
.result-table th {
    background-color: #3A1A16 !important;
    color: #F0C060 !important;
    padding: 10px 12px;
    text-align: left;
    border-bottom: 2px solid #7A4A40;
    font-weight: 700;
    white-space: nowrap;
}
.result-table td {
    background-color: #2E1210 !important;
    color: #FCF2D9 !important;
    padding: 9px 12px;
    border-bottom: 1px solid #4A2A20;
    vertical-align: middle;
}
.result-table tr:hover td {
    background-color: #3A1A16 !important;
}
.result-table a {
    color: #6AAFE6 !important;
    text-decoration: none;
}
.result-table a:hover {
    color: #90CFFF !important;
    text-decoration: underline;
}
.badge-instock {
    background-color: #1A4A2A;
    color: #70E090;
    border-radius: 12px;
    padding: 3px 10px;
    font-size: 12px;
    font-weight: 600;
    white-space: nowrap;
}
.badge-outstock {
    background-color: #4A1A1A;
    color: #E07070;
    border-radius: 12px;
    padding: 3px 10px;
    font-size: 12px;
    font-weight: 600;
    white-space: nowrap;
}
.price-cell {
    font-weight: 700;
    color: #F0C060 !important;
    white-space: nowrap;
}



# /* ── Scraping progress header ── */
# p.progress-header-text {
#     color: #4FD6D4 !important;
#     font-size: 16px !important;
#     # font-weight: bold !important;
#     # text-decoration: underline !important;
#     margin-bottom: 4px !important;
# }




/* ── Live progress area ── */
.progress-store {
    background-color: #1A1A3A;
    border-left: 3px solid #3A5ABD;
    border-radius: 4px;
    padding: 6px 12px;
    margin-bottom: 4px;
    font-size: 13px;
}
.progress-store-done {
    border-left-color: #3ABD6A !important;
}
.progress-store-skipped {
    border-left-color: #888888 !important;
    opacity: 0.55;
}
.progress-store-error {
    border-left-color: #BD3A3A !important;
}


            

/* ── Stores panel container FIX ── */
/* Target the wrapper that Streamlit creates for bordered containers */
[data-testid="stVerticalBlockBorderWrapper"] {
    background-color: #1A1A3A !important;
    border: 1px solid #2A2A5A !important;
    border-radius: 10px !important;
}

/* IMPORTANT: Streamlit places a div inside the wrapper with a default 
   background. We must force it to be transparent. */
[data-testid="stVerticalBlockBorderWrapper"] > div {
    background-color: transparent !important;
}

/* Style the checkboxes inside this container to ensure visibility */
[data-testid="stVerticalBlockBorderWrapper"] [data-testid="stCheckbox"] {
    background-color: #24244A !important;
    padding: 8px !important;
    border-radius: 6px !important;
    margin-bottom: 5px !important;
}

            


/* ── Code / text area for copy ── */
[data-testid="stCode"] {
    background-color: #1A0E0C !important;
    border: 1px solid #4A2A20 !important;
    border-radius: 6px !important;
}
[data-testid="stCode"] code {
    color: #D0C0A0 !important;
}

/* ── Spinner text ── */
[data-testid="stSpinner"] p {
    color: #FCF2D9 !important;
}

/* ── Divider ── */
hr {
    border-color: #4A2A20 !important;
}

/* ── Expander ── */
[data-testid="stExpander"] {
    background-color: #1A1A3A !important;
    border: 1px solid #2A2A5A !important;
    border-radius: 8px !important;
}

/* ── Scrollbar ── */
::-webkit-scrollbar { width: 8px; height: 8px; }
::-webkit-scrollbar-track { background: #1A0A08; }
::-webkit-scrollbar-thumb { background: #5A2A20; border-radius: 4px; }
::-webkit-scrollbar-thumb:hover { background: #7A3A28; }
</style>
""", unsafe_allow_html=True)

# ── Session state initialisation ─────────────────────────────────────────────
for key, default in [
    ("query", ""),
    ("input_key", 0),
    ("results", None),
    ("show_copy_exact", False),
    ("show_copy_partial", False),
    ("trigger_search", False),
    ("show_stores", False),
    ("selected_stores", [s["name"] for s in STORE_LIST]),
    ("anon_session_id", ""),
    ("internal_traffic", False),
]:
    if key not in st.session_state:
        st.session_state[key] = default

if not st.session_state.anon_session_id:
    st.session_state.anon_session_id = uuid.uuid4().hex

# Open the app with ?internal=1 to keep your own testing out of the store numbers.
if st.query_params.get("internal") == "1":
    st.session_state.internal_traffic = True


def _set_selected_stores(store_names):
    """Persist store selection even when the stores panel is hidden."""
    selected_lookup = set(store_names)
    st.session_state.selected_stores = [
        s["name"] for s in STORE_LIST if s["name"] in selected_lookup
    ]
    for s in STORE_LIST:
        st.session_state[f"chk_{s['name']}"] = s["name"] in selected_lookup


def _sync_selected_stores_from_checkboxes():
    """Copy checkbox values into persistent session state."""
    st.session_state.selected_stores = [
        s["name"] for s in STORE_LIST if st.session_state.get(f"chk_{s['name']}", False)
    ]


# Always rehydrate checkbox widget state from the persistent selection.
# Streamlit removes widget keys when checkboxes aren't rendered (panel closed),
# so we must force-write them every run before the panel could render.
_selected_set = set(st.session_state.selected_stores)
for s in STORE_LIST:
    st.session_state[f"chk_{s['name']}"] = s["name"] in _selected_set


# ── Sidebar ──────────────────────────────────────────────────────────────────
with st.sidebar:
    st.markdown('<div style="border-top:2px solid #8F6863; margin-top:4px; margin-bottom:4px;"></div>', unsafe_allow_html=True)
    st.markdown("""
        <p style="color:#FCF2D9; font-size:16px; margin:0 0 2px 0;">
            💰 Support me!<br>
            Your support helps me maintain and improve the app.
        </p>
    """, unsafe_allow_html=True)
    st.markdown("""
        <style>
        .bmc-button {
            background-color:#3679AD; color:white; border:none;
            border-radius:8px; padding:10px 20px; font-size:16px;
            font-weight:bold; cursor:pointer; margin-top:5px;
            margin-bottom:8px; transition: all 0.3s ease;
        }
        .bmc-button:hover { background-color:#003AAB; transform: scale(1.05); }
        </style>
        <a href="https://buymeacoffee.com/vasileios" target="_blank">
            <button class="bmc-button">☕ Buy Me a Coffee</button>
        </a>
    """, unsafe_allow_html=True)

    _app_dir = os.path.dirname(os.path.abspath(__file__))
    guru_logo_path = os.path.join(_app_dir, "assets", "images", "guru_logo.png")
    scout_logo_path = os.path.join(_app_dir, "assets", "images", "scout_logo.png")

    def render_sidebar_promo_card(image_path, target_url, title, description, width=48):
        image_html = ""
        if os.path.exists(image_path):
            with open(image_path, "rb") as img_file:
                encoded_image = base64.b64encode(img_file.read()).decode()
            image_html = f'<img src="data:image/png;base64,{encoded_image}" alt="{title}" style="width:{width}px; height:auto; display:block; border-radius:8px; flex-shrink:0;">'

        st.html(
            f'''
            <style>body {{ margin:0; padding:0; }}</style>
            <a href="{target_url}" target="_blank" rel="noopener noreferrer"
               style="display:block; text-decoration:none; cursor:pointer;
                      background-color:#331D42; border:1px solid #6A2B96;
                      border-radius:10px; padding:10px 12px; margin:2px 0;">
                <div style="display:flex; align-items:center; gap:10px; margin-bottom:4px;">
                    {image_html}
                    <span style="color:#FCF2D9; font-size:15px; font-weight:700;">{title}</span>
                </div>
                <p style="color:#E6D8F0; font-size:12px; margin:0; line-height:1.4;">{description}</p>
            </a>
            '''
        )

    st.markdown('<br><div style="border-top:2px solid #8F6863; margin-top:4px; margin-bottom:4px;"></div>', unsafe_allow_html=True)
    st.markdown('<p style="color:#FCF2D9; font-size:14px; font-weight:600; margin:0 0 4px 0;">🎮 Check my other apps!</p>', unsafe_allow_html=True)
    render_sidebar_promo_card(
        guru_logo_path,
        "https://boardgame-guru.streamlit.app/",
        "BoardGame Guru",
        "Upload rulebooks and ask rules questions instantly.",
    )

    render_sidebar_promo_card(
        scout_logo_path,
        "https://boardgame-scout.streamlit.app/",
        "BoardGame Scout",
        "Discover games and get recommendations through the official BoardGameGeek API.",
    )

    st.markdown('<br><div style="border-top:2px solid #8F6863; margin-top:4px; margin-bottom:4px;"></div>', unsafe_allow_html=True)
    st.markdown("""
        <p style="color:#B8A898; font-size:13px; line-height:1.5; margin:0;">
            <strong>Disclaimer</strong><br>
            The prices, availability, and links shown in this app are collected automatically and may not always be fully accurate. Store websites can change their structure, product pages, or stock information at any time, which may affect the results displayed here. Please verify all details directly on the store’s website before making any purchase decision.
        </p>
    """, unsafe_allow_html=True)

# ── Header ───────────────────────────────────────────────────────────────────
col1, col2 = st.columns([1, 6], gap="small")
with col1:
    if os.path.exists("assets/images/Broke_logo_down.png"):
        st.image("assets/images/Broke_logo_down.png", width=120)
with col2:
    st.markdown("<h1 style='color:#FAFAFA; margin-top: 10px; margin-left: -10px;'>BoardGame Broke</h1>", unsafe_allow_html=True)

st.markdown("<p style='color:#B8A898; font-size:17px; margin-top:0;'>Compare board game prices across Greek stores</p>", unsafe_allow_html=True)
st.markdown("---")

def format_price_display(price_value):
    """Render price for UI without showing misleading currency prefix for missing values."""
    if price_value is None:
        return "N/A"
    if isinstance(price_value, str) and price_value.strip().upper() == "N/A":
        return "N/A"
    return f"€{price_value}"

# ── Helper: build HTML result table ──────────────────────────────────────────
def build_html_table(items, section, click_context):
    rows = ""
    for position, item in enumerate(items, start=1):
        store_link = build_store_link(item, section, position, click_context, "table")
        stock_badge = (
            '<span class="badge-instock">✅ In Stock</span>'
            if item["in_stock"]
            else '<span class="badge-outstock">❌ Out of Stock</span>'
        )
        name_escaped = item["name"].replace("<", "&lt;").replace(">", "&gt;")
        price_display = format_price_display(item.get("price"))
        rows += f"""
        <tr>
            <td>{name_escaped}</td>
            <td>{item['store']}</td>
            <td class="price-cell">{price_display}</td>
            <td>{stock_badge}</td>
            <td><a href="{store_link}" target="_blank" rel="noopener">🔗 View</a></td>
        </tr>"""
    return f"""
    <div style="overflow-x:auto;">
    <table class="result-table">
        <thead>
            <tr>
                <th>Name</th>
                <th>Store</th>
                <th>Price (€)</th>
                <th>Availability</th>
                <th>Link</th>
            </tr>
        </thead>
        <tbody>{rows}</tbody>
    </table>
    </div>"""

# ── Helper: build plain-text copy block ──────────────────────────────────────
def build_copy_text(items):
    lines = ["Name\t\tStore\t\tPrice (€)\tAvailability\tLink"]
    lines.append("-" * 90)
    for item in items:
        stock = "In Stock" if item["in_stock"] else "Out of Stock"
        lines.append(f"{item['name']}\t{item['store']}\t{format_price_display(item.get('price'))}\t{stock}\t{item['url']}")
    return "\n".join(lines)


def build_results_pdf(search_term, exact_matches, partial_matches, click_context):
    """Generate a styled PDF for exact and partial matches with clickable product links."""
    try:
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
        from reportlab.lib.units import cm
        from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.pdfmetrics import registerFontFamily
        from reportlab.pdfbase.ttfonts import TTFont
    except Exception:
        return None

    # Register Unicode font to support Greek accented characters in PDF output.
    font_name = "Helvetica"
    font_name_bold = "Helvetica-Bold"
    greek_required_chars = "έώόίάήύΈΏΌΊΆΉΎ"
    font_candidates = [
        {
            "family": "DejaVuSans",
            "regular_paths": [
                str(pathlib.Path(__file__).parent / "assets" / "fonts" / "DejaVuSans.ttf"),
                "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
                "/usr/share/fonts/dejavu/DejaVuSans.ttf",
            ],
            "bold_paths": [
                str(pathlib.Path(__file__).parent / "assets" / "fonts" / "DejaVuSans-Bold.ttf"),
                "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
                "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
            ],
        },
        {
            "family": "LiberationSans",
            "regular_paths": [
                "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
                "/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf",
            ],
            "bold_paths": [
                "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
                "/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf",
            ],
        },
        {
            "family": "FreeSans",
            "regular_paths": [
                "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
            ],
            "bold_paths": [
                "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
            ],
        },
        {
            "family": "NotoSans",
            "regular_paths": [
                "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
                "/usr/share/fonts/opentype/noto/NotoSans-Regular.ttf",
            ],
            "bold_paths": [
                "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
                "/usr/share/fonts/opentype/noto/NotoSans-Bold.ttf",
            ],
        },
    ]

    def _first_existing(paths):
        for candidate in paths:
            if os.path.exists(candidate):
                return candidate
        return None

    def _supports_greek_tonos(registered_font_name):
        try:
            face = pdfmetrics.getFont(registered_font_name).face
            char_widths = getattr(face, "charWidths", {}) or {}
            return all(ord(ch) in char_widths for ch in greek_required_chars)
        except Exception:
            return False

    # Last-resort globbing for Linux distros with different font directory layouts.
    glob_regular_map = {
        "DejaVuSans": "/usr/share/fonts/**/DejaVuSans.ttf",
        "LiberationSans": "/usr/share/fonts/**/LiberationSans-Regular.ttf",
        "FreeSans": "/usr/share/fonts/**/FreeSans.ttf",
        "NotoSans": "/usr/share/fonts/**/NotoSans-Regular.ttf",
    }
    glob_bold_map = {
        "DejaVuSans": "/usr/share/fonts/**/DejaVuSans-Bold.ttf",
        "LiberationSans": "/usr/share/fonts/**/LiberationSans-Bold.ttf",
        "FreeSans": "/usr/share/fonts/**/FreeSansBold.ttf",
        "NotoSans": "/usr/share/fonts/**/NotoSans-Bold.ttf",
    }

    for font_info in font_candidates:
        family = font_info["family"]
        regular_path = _first_existing(font_info["regular_paths"])
        bold_path = _first_existing(font_info["bold_paths"])

        if not regular_path:
            regular_glob = glob.glob(glob_regular_map[family], recursive=True)
            regular_path = regular_glob[0] if regular_glob else None

        if not bold_path:
            bold_glob = glob.glob(glob_bold_map[family], recursive=True)
            bold_path = bold_glob[0] if bold_glob else None

        if not regular_path:
            continue

        try:
            regular_name = f"{family}-Regular"
            bold_name = f"{family}-Bold"
            pdfmetrics.registerFont(TTFont(regular_name, regular_path))
            if not _supports_greek_tonos(regular_name):
                continue
            if bold_path:
                pdfmetrics.registerFont(TTFont(bold_name, bold_path))
                font_name_bold = bold_name if _supports_greek_tonos(bold_name) else regular_name
            else:
                font_name_bold = regular_name

            font_name = regular_name
            registerFontFamily(family, normal=font_name, bold=font_name_bold)
            break
        except Exception:
            continue

    def _pdf_text(value):
        # Normalize to NFC so Greek accented letters are emitted as precomposed glyphs.
        return unicodedata.normalize("NFC", str(value or ""))

    def _pdf_paragraph_text(value):
        return escape(_pdf_text(value))

    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=1.2 * cm,
        rightMargin=1.2 * cm,
        topMargin=1.0 * cm,
        bottomMargin=1.0 * cm,
        title=f"BoardGame Broke Results - {search_term}",
    )

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "TitleCustom",
        parent=styles["Title"],
        fontName=font_name_bold,
        fontSize=20,
        textColor=colors.HexColor("#7578BF"),
        spaceAfter=6,
    )
    subtitle_style = ParagraphStyle(
        "SubtitleCustom",
        parent=styles["Normal"],
        fontName=font_name,
        fontSize=10,
        textColor=colors.HexColor("#444444"),
        spaceAfter=4,
    )
    search_term_style = ParagraphStyle(
        "SearchTermValue",
        parent=styles["Normal"],
        fontName=font_name_bold,
        fontSize=16,
        textColor=colors.HexColor("#222222"),
        spaceAfter=10,
    )
    section_style = ParagraphStyle(
        "SectionCustom",
        parent=styles["Heading2"],
        fontName=font_name_bold,
        fontSize=13,
        textColor=colors.HexColor("#7578BF"),
        spaceBefore=8,
        spaceAfter=6,
    )
    body_style = ParagraphStyle("BodySmall", parent=styles["Normal"], fontName=font_name, fontSize=8.7, leading=10.5)
    link_style = ParagraphStyle("LinkSmall", parent=body_style, fontName=font_name, textColor=colors.HexColor("#3D56C5"))

    story = [
        Paragraph("BoardGame Broke - Search Results", title_style),
        Paragraph(
            f"Search term:",
            subtitle_style,
        ),
        Paragraph(_pdf_paragraph_text(search_term), search_term_style),
        Paragraph(
            f"Generated: {datetime.now().strftime('%Y-%m-%d %H:%M')}",
            subtitle_style,
        ),
    ]

    def add_section(title, items, section):
        story.append(Paragraph(title, section_style))
        if not items:
            story.append(Paragraph("No results found.", body_style))
            story.append(Spacer(1, 8))
            return

        table_data = [[
            Paragraph("<b>Name</b>", body_style),
            Paragraph("<b>Store</b>", body_style),
            Paragraph("<b>Price</b>", body_style),
            Paragraph("<b>Availability</b>", body_style),
            Paragraph("<b>View</b>", body_style),
        ]]

        for position, item in enumerate(items, start=1):
            stock_text = _pdf_text("In Stock" if item.get("in_stock") else "Out of Stock")
            url = _pdf_text(build_store_link(item, section, position, click_context, "pdf"))
            price_value = item.get('price', '')
            price_cell = "N/A" if str(price_value).strip().upper() == "N/A" else f"€ {price_value}"
            if url:
                safe_url = escape(url, {'"': '&quot;', "'": '&#39;'})
                link_cell = Paragraph(f"<link href='{safe_url}'>View</link>", link_style)
            else:
                link_cell = Paragraph("-", body_style)
            table_data.append([
                Paragraph(_pdf_paragraph_text(item.get("name", "")), body_style),
                Paragraph(_pdf_paragraph_text(item.get("store", "")), body_style),
                Paragraph(_pdf_paragraph_text(price_cell), body_style),
                Paragraph(_pdf_paragraph_text(stock_text), body_style),
                link_cell,
            ])

        col_widths = [8.0 * cm, 3.0 * cm, 2.0 * cm, 2.4 * cm, 2.3 * cm]
        table = Table(table_data, colWidths=col_widths, repeatRows=1)
        table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#7578BF")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("FONTNAME", (0, 0), (-1, 0), font_name_bold),
            ("ALIGN", (2, 1), (2, -1), "RIGHT"),
            ("ALIGN", (3, 1), (3, -1), "CENTER"),
            ("ALIGN", (4, 1), (4, -1), "CENTER"),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("FONTNAME", (0, 1), (-1, -1), font_name),
            ("BOX", (0, 0), (-1, -1), 1, colors.black),
            ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.black),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.HexColor("#F7F7FF"), colors.HexColor("#ECECFA")]),
            ("LEFTPADDING", (0, 0), (-1, -1), 6),
            ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ]))
        story.append(table)
        story.append(Spacer(1, 10))

    add_section("Exact Matches", exact_matches, "exact")
    add_section("Partial Matches", partial_matches, "partial")

    doc.build(story)
    return buffer.getvalue()

# ── Search input ─────────────────────────────────────────────────────────────
_input_key = f"_search_input_{st.session_state.input_key}"

def _on_input_change():
    """Called when user presses Enter in the text input."""
    if st.session_state[_input_key].strip():
        st.session_state.trigger_search = True

query_input = st.text_input(
    "Enter board game title",
    key=_input_key,
    placeholder="e.g. Catan, Wingspan, Pandemic…",
)
st.caption("🔍 Search looks for exact title matches. Partial matches are shown separately.")

# ── Buttons ───────────────────────────────────────────────────────────────────
selected_store_count = len(st.session_state.selected_stores)
stores_button_label = f"🏪 Stores ({selected_store_count}/{len(STORE_LIST)})"

# 3 equal columns (wide enough for longest label) + spacer pushing them left
col_search, col_reset, col_stores, _ = st.columns([1, 1, 1, 2], gap="small")

with col_search:
    st.markdown('<div class="search-btn">', unsafe_allow_html=True)
    search_clicked = st.button("🔍 Search", key="btn_search", use_container_width=True)
    st.markdown('</div>', unsafe_allow_html=True)

with col_reset:
    st.markdown('<div class="reset-btn">', unsafe_allow_html=True)
    reset_clicked = st.button("🔄 Reset", key="btn_reset", use_container_width=True)
    st.markdown('</div>', unsafe_allow_html=True)

with col_stores:
    st.markdown('<div class="stores-btn">', unsafe_allow_html=True)
    stores_clicked = st.button(stores_button_label, key="btn_stores", use_container_width=True)
    st.markdown('</div>', unsafe_allow_html=True)

# ── Reset logic ───────────────────────────────────────────────────────────────
if reset_clicked:
    st.session_state.query = ""
    st.session_state.input_key += 1  # forces a fresh empty text input widget
    st.session_state.results = None
    st.session_state.show_copy_exact = False
    st.session_state.show_copy_partial = False
    st.session_state.trigger_search = False
    st.session_state.show_stores = False
    # Keep selected_stores as-is on reset (user preference)
    st.rerun()


# ── Hide stores panel when Search is clicked ─────────────────────────────────
if search_clicked and st.session_state.show_stores:
    st.session_state.show_stores = False

# ── Stores panel toggle ───────────────────────────────────────────────────────
if stores_clicked:
    st.session_state.show_stores = not st.session_state.show_stores
    st.session_state.trigger_search = False  # Don't trigger search when just toggling stores panel
    st.rerun()

# ── Render stores panel ───────────────────────────────────────────────────────
if st.session_state.show_stores:
    st.markdown('<div class="section-header">🏪 Stores to Search</div>', unsafe_allow_html=True)

    sel_col1, sel_col2, _ = st.columns([1, 1, 3], gap="small")
    with sel_col1:
        st.markdown('<div class="selectall-btn">', unsafe_allow_html=True)
        if st.button("✅ Select All", key="btn_select_all", use_container_width=True):
            _set_selected_stores([s["name"] for s in STORE_LIST])
            st.rerun()
        st.markdown('</div>', unsafe_allow_html=True)

    with sel_col2:
        st.markdown('<div class="deselectall-btn">', unsafe_allow_html=True)
        if st.button("❌ Deselect All", key="btn_deselect_all", use_container_width=True):
            _set_selected_stores([])
            st.rerun()
        st.markdown('</div>', unsafe_allow_html=True)

    with st.container(border=True):
        num_cols = 3
        store_cols = st.columns(num_cols)
        for idx, store in enumerate(STORE_LIST):
            sname = store["name"]
            col = store_cols[idx % num_cols]
            with col:
                key = f"chk_{sname}"
                st.checkbox(
                    f"**{sname}**",
                    key=key,
                    on_change=_sync_selected_stores_from_checkboxes,
                )
              

    n_selected = sum(1 for s in STORE_LIST if st.session_state.get(f"chk_{s['name']}", False))
    st.markdown(
        f"<p style='color:#F0C060; font-size:13px; margin-top:8px;'>"
        f"<strong>{n_selected}</strong> of <strong>{len(STORE_LIST)}</strong> stores selected.</p>",
        unsafe_allow_html=True,
    )
    st.markdown("---")

    st.markdown('</div>', unsafe_allow_html=True)

# ── Hide the entire stores panel when closed ─────────────────────────────────
if not st.session_state.show_stores:
    st.markdown("""
        <style>
        #stores-panel-wrapper {
            display: none !important;
            visibility: hidden !important;
            height: 0 !important;
            overflow: hidden !important;
        }
        </style>
    """, unsafe_allow_html=True)



# ── Determine if we should run a search ──────────────────────────────────────
results_panel = st.empty()

run_search = search_clicked or st.session_state.trigger_search
current_query = query_input.strip()

if run_search and current_query:
    # Reset copy toggles for new search
    st.session_state.show_copy_exact = False
    st.session_state.show_copy_partial = False
    st.session_state.trigger_search = False
    st.session_state.query = current_query
    st.session_state.results = None  
    st.session_state.search_in_progress = True  
    results_panel.empty()


    # Use the persistent selection so hidden widgets do not reset the search scope
    active_stores = st.session_state.selected_stores.copy()
    search_start_ts = datetime.utcnow()

    if not active_stores:
        st.warning("⚠️ No stores selected. Please tick at least one store in **Stores to Search**.")
        log_usage_event(
            "search",
            query=current_query,
            status="failed",
            reason="no_stores_selected",
        )


    else:
        # ── "Searching…" spinner — appears above progress panel
        spinner_ph = st.empty()

        # ── Live progress display ─────────────────────────────────────────────
        # progress_header = st.empty()
        # progress_header.markdown(
        #     "<p class='progress-header-text'>Scraping progress:</p>",
        #     unsafe_allow_html=True,
        # )
        # One placeholder per store, distributed across 3 columns
        progress_cols = st.columns(3)
        store_placeholders = {
            s["name"]: progress_cols[i % 3].empty()
            for i, s in enumerate(STORE_LIST)
        }

        # Initialise placeholders
        for s in STORE_LIST:
            sname = s["name"]
            ph = store_placeholders[sname]
            if sname in active_stores:
                ph.markdown(
                    f"<div class='progress-store'>⏳ <strong>{sname}</strong> — waiting…</div>",
                    unsafe_allow_html=True,
                )
            else:
                ph.markdown(
                    f"<div class='progress-store progress-store-skipped'>⏭️ <strong>{sname}</strong> — skipped</div>",
                    unsafe_allow_html=True,
                )

        import urllib.parse as _urlparse


        def _search_with_live_updates(game_query, active_store_names):
            """Scraping loop with live Streamlit progress updates and parallel store fetching."""
            from concurrent.futures import ThreadPoolExecutor, as_completed as _as_completed

            _m = _mod  # use already-loaded module — no re-import on every search

            encoded_query = _urlparse.quote_plus(game_query)
            all_stores = [
                {"name": "Ozon.gr",          "url": f"https://www.ozon.gr/instantsearchplus/result/?q={encoded_query}"},
                {"name": "Meeple On Board",  "url": f"https://meepleonboard.gr/?s={encoded_query}&post_type=product"},
                {"name": "The Game Rules",   "url": f"https://www.thegamerules.com/index.php?route=product/search&search={encoded_query}&description=true"},
                {"name": "Fantasy Shop",     "url": _m.build_fantasyshop_search_url(game_query)},
                {"name": "Boards of Madness","url": f"https://boardsofmadness.com/?s={encoded_query}&post_type=product&dgwt_wcas=1"},
                {"name": "Nerdom",           "url": "https://www.nerdom.gr/el/epitrapezia-pazl/epitrapezia-paixnidia"},
                {"name": "eFantasy",         "url": f"https://www.efantasy.gr/el/search-results?αναζήτηση={encoded_query}"},
                {"name": "Mystery Bay",      "url": f"https://www.mystery-bay.com/search-results?q={encoded_query}"},
                {"name": "Meeple Planet",    "url": f"https://meeple-planet.com/?s={encoded_query}&post_type=product"},
                {"name": "epitrapez.io",     "url": f"https://epitrapez.io/?s={encoded_query}&post_type=product&dgwt_wcas=1"},
                {"name": "No Label X",       "url": f"https://www.skroutz.gr/c/259/epitrapezia/shop/7101/No-Label-X.html?keyphrase={encoded_query}"},
                {"name": "SoHotTCG",         "url": f"https://www.skroutz.gr/c/259/epitrapezia/shop/27427/SoHotTCG.html?keyphrase={encoded_query}"},
                {"name": "RollnPlay",        "url": f"https://rollnplay.gr/?term=&s={encoded_query}&post_type=product&taxonomy=product_cat"},
                {"name": "PlayceShop",       "url": f"https://shop.playce.gr/?s={encoded_query}&post_type=product&dgwt_wcas=1"},
                {"name": "Politeia",         "url": f"https://www.politeianet.gr/el/search-results?query={encoded_query}"},
                {"name": "Crystal Lotus",    "url": f"https://crystallotus.eu/search?q={encoded_query}&type=product%2Carticle%2Cpage%2Ccollection&options%5Bprefix%5D=last"},
                {"name": "Kaissa",           "url": f"https://kaissagames.com/b2c_gr/catalogsearch/result/?q={encoded_query}"},
                {"name": "Tech City",        "url": f"https://www.skroutz.gr/c/259/epitrapezia/shop/23412/Tech-City.html?keyphrase={encoded_query}"},
                {"name": "Game Theory",      "url": f"https://www.skroutz.gr/c/259/epitrapezia/shop/23636/Game-Theory.html?keyphrase={encoded_query}"},
                {"name": "Gaming Galaxy",    "url": f"https://ggalaxy.gr/catalogsearch/result/?q={encoded_query}"},
                {"name": "The Dragonphoenix Inn", "url": f"https://innkeeper.gr/?s={encoded_query}&post_type=product&dgwt_wcas=1"},
                {"name": "Lex Hobby Store",  "url": f"https://www.skroutz.gr/c/259/epitrapezia/shop/29102/Lex-Hobby-Store.html?keyphrase={encoded_query}"},
                {"name": "GenX",             "url": f"https://www.skroutz.gr/c/259/epitrapezia/shop/27812/GenX-Gaming-Store.html?keyphrase={encoded_query}"},
                {"name": "The Bunker",       "url": f"https://www.skroutz.gr/c/259/epitrapezia/shop/20233/The-Bunker.html?keyphrase={encoded_query}"},
                {"name": "Public",           "url": f"https://www.public.gr/search/?text={encoded_query}&type=product"},
                {"name": "VP shop",          "url": f"https://shop.vpsaga.com/?s={encoded_query}&post_type=product"},
                {"name": "kiddylab",         "url": f"https://www.kiddylab.gr/search-results?s={encoded_query}"},
                {"name": "Avalon Games",     "url": f"https://avalongames.gr/index.php?route=product/search&search={encoded_query}&description=true"},
                {"name": "Fantasy Gate",     "url": f"https://www.fantasygate.gr/search/result?search={encoded_query}"},
                {"name": "Cosmic Realms",    "url": "https://www.cosmicrealms.gr/collections/board-games"},
                {"name": "Roll 'n' Trade",   "url": "https://rollntrade.com/product-category/board-games/"},
                {"name": "Hobby Planet",     "url": f"https://www.skroutz.gr/c/259/epitrapezia/shop/22418/Hobbyplanet.html?keyphrase={encoded_query}"},
                {"name": "Perfect Toys",     "url": "https://www.perfectoys.gr/oikogeneiaka-epitrapezia-1"},
                {"name": "My Friends Games", "url": "https://myfriendsgames.com/"},
                {"name": "One More Game",    "url": "https://onemoregame.gr/el/category/epitrapezia-paichnidia"},
                {"name": "Miniature Games",  "url": "https://www.miniaturegames.gr/Board-Games"},
                {"name": "Playhouse",        "url": "https://playhousegames.eu/product-category/board-games/"},
                {"name": "SD Boardgames",    "url": f"https://www.sdboardgames.com/search?q={encoded_query}"},
                {"name": "Dragons Eye Store", "url": f"https://www.skroutz.gr/c/259/epitrapezia/shop/12298/Dragons-Eye-Store.html?keyphrase={encoded_query}"}
            ]
            stores = [s for s in all_stores if s["name"] in active_store_names]

            combined_data = {
                "search_term": game_query,
                "exact_matches": [],
                "all_results": [],
                "store_stats": {},
            }
            # Max 2 simultaneous Firecrawl API calls. Per-minute pacing is enforced
            # centrally by _firecrawl_limiter in BoardGame-Broke.py; this just caps
            # how many browser scrapes are open at once.
            firecrawl_sem = threading.Semaphore(2)

            # ── dispatch: HTML/markdown content parser ───────────────────────────
            def _parse_content(sname, content, query):
                if sname == "The Game Rules":        return _m.parse_thegamerules_html(content, query)
                if sname == "epitrapez.io":          return _m.parse_epitrapezio_html(content, query)
                if sname == "Fantasy Shop":          return _m.parse_fantasyshop_html(content, query)
                if sname == "VP shop":               return _m.parse_vpshop_html(content, query)
                if sname == "Ozon.gr":               return _m.parse_ozon_html(content, query)
                if sname == "Meeple On Board":       return _m.parse_meepleonboard_html(content, query)
                if sname == "No Label X":            return _m.parse_nolabelx_html(content, query)
                if sname == "Lex Hobby Store":       return _m.parse_lexhobby_html(content, query)
                if sname == "SoHotTCG":              return _m.parse_sohottcg_html(content, query)
                if sname == "Tech City":             return _m.parse_techcity_html(content, query)
                if sname == "Game Theory":           return _m.parse_gametheory_html(content, query)
                if sname == "Mystery Bay":           return _m.parse_mysterybay_html(content, query)
                if sname == "Meeple Planet":         return _m.parse_meepleplanet_html(content, query)
                if sname == "Boards of Madness":     return _m.parse_boardsofmadness_html(content, query)
                if sname == "GamesUniverse":         return _m.parse_gamesuniverse_html(content, query)
                if sname == "PlayceShop":            return _m.parse_playceshop_html(content, query)
                if sname == "Politeia":              return _m.parse_politeia_html(content, query)
                if sname == "Crystal Lotus":         return _m.parse_crystallotus_html(content, query)
                if sname == "Kaissa":                return _m.parse_kaissa_html(content, query)
                if sname == "Gaming Galaxy":         return _m.parse_gaminggalaxy_html(content, query)
                if sname == "The Dragonphoenix Inn": return _m.parse_dragonphoenixinn_html(content, query)
                if sname == "GenX":                  return _m.parse_skroutz_shop_html(content, query)
                if sname == "The Bunker":            return _m.parse_skroutz_shop_html(content, query)
                if sname == "Hobby Planet":          return _m.parse_skroutz_shop_html(content, query)
                if sname == "Dragons Eye Store":     return _m.parse_skroutz_shop_html(content, query)
                if sname == "Public":                return _m.parse_public_html(content, query)
                if sname == "kiddylab":              return _m.parse_kiddylab_html(content, query)
                if sname == "Avalon Games":          return _m.parse_avalongames_html(content, query)
                if sname == "Fantasy Gate":          return _m.parse_fantasygate_html(content, query)
                if sname == "RollnPlay":             return _m.parse_rollnplay_html(content, query)
                return []

            # ── merge products into combined_data — call from main thread only ───
            def _add_products(sname, raw_products, target_query, seen_urls):
                added = 0
                added_exact = 0
                for p in raw_products:
                    if isinstance(p, dict):
                        p_name  = p.get("name", "")
                        p_price = p.get("price", 0.0)
                        p_stock = p.get("is_in_stock", False)
                        p_url   = p.get("url", "")
                    else:
                        p_name  = getattr(p, "name", "")
                        p_price = getattr(p, "price", 0.0)
                        p_stock = getattr(p, "is_in_stock", False)
                        p_url   = getattr(p, "url", "")
                    if not p_url or p_url in seen_urls:
                        continue
                    match_text  = _m.store_match_text(sname)
                    query_norm  = match_text(target_query)
                    query_words = query_norm.split() if query_norm else []
                    name_norm   = _m.eFantasy_match_text(p_name) if sname == "eFantasy" else match_text(p_name)
                    if not _m._query_words_in_text(query_words, name_norm):
                        continue
                    if sname == "Ozon.gr":
                        comparison_name = _m.sanitize_ozon_name(p_name)
                        exact_target    = _m.sanitize_ozon_name(target_query)
                    elif sname == "eFantasy":
                        comparison_name = _m.sanitize_efantasy_name(p_name)
                        exact_target    = _m.sanitize_efantasy_name(target_query)
                    elif sname == "Public":
                        comparison_name = _m.sanitize_public_name(p_name)
                        exact_target    = _m.sanitize_public_name(target_query)
                    elif sname == "Roll 'n' Trade":
                        comparison_name = _m.sanitize_rollntrade_name(p_name)
                        exact_target    = _m.sanitize_rollntrade_name(target_query)
                    elif sname == "Perfect Toys":
                        comparison_name = _m.sanitize_perfecttoys_name(p_name)
                        exact_target    = _m.sanitize_perfecttoys_name(target_query)
                    elif sname == "My Friends Games":
                        comparison_name = _m.sanitize_myfriendsgames_name(p_name)
                        exact_target    = _m.sanitize_myfriendsgames_name(target_query)
                    elif sname == "One More Game":
                        comparison_name = _m.sanitize_onemoregame_name(p_name)
                        exact_target    = _m.sanitize_onemoregame_name(target_query)
                    elif sname == "Miniature Games":
                        comparison_name = _m.sanitize_miniaturegames_name(p_name)
                        exact_target    = _m.sanitize_miniaturegames_name(target_query)
                    elif sname == "Playhouse":
                        comparison_name = _m.sanitize_playhouse_name(p_name)
                        exact_target    = _m.sanitize_playhouse_name(target_query)
                    elif sname == "SD Boardgames":
                        # Used and damaged copies come back as None, so never as exact.
                        comparison_name = _m.sanitize_sdboardgames_name(p_name)
                        exact_target    = _m.sanitize_sdboardgames_name(target_query)
                    elif sname in _m.SKROUTZ_STORES:
                        comparison_name = _m.normalize_for_match(
                            _m.sanitize_nolabelx_name(p_name) if sname != "Lex Hobby Store"
                            else _m.sanitize_lexhobby_name(p_name)
                        )
                        exact_target = _m.normalize_for_match(target_query)
                    else:
                        comparison_name = _m.normalize_for_match(p_name)
                        exact_target    = _m.normalize_for_match(target_query)
                    entry = {
                        "name": p_name, "url": p_url, "in_stock": p_stock,
                        "price": _m.format_price_for_output(p_price), "store": sname,
                    }
                    combined_data["all_results"].append(entry)
                    seen_urls.add(p_url)
                    added += 1
                    if comparison_name == exact_target:
                        combined_data["exact_matches"].append(entry)
                        added_exact += 1
                return added, added_exact

            # ── Firecrawl helpers ─────────────────────────────────────────────────
            def _scrape_content(store, url, sem):
                """Return the page's html and markdown, or an error message."""
                with sem:
                    result, error = _m.scrape_with_retry(
                        _m.app, url, store["name"],
                        max_retries=1, use_html_fallback=True,
                    )
                if error:
                    return "", error
                html_c = result.html     if hasattr(result, "html")     and result.html     else ""
                md_c   = result.markdown if hasattr(result, "markdown") and result.markdown else ""
                return html_c + md_c, None

            def _with_more_skroutz_pages(store, content, sem):
                """Append later result pages while they keep finding the game."""
                page = content
                for _ in range(_m.SKROUTZ_MAX_EXTRA_PAGES):
                    next_url = _m.skroutz_next_page_url(page)
                    if not next_url or not _parse_content(store["name"], page, game_query):
                        break
                    page, error = _scrape_content(store, next_url, sem)
                    if error:
                        break
                    content += page
                return content

            def _firecrawl_store_products(store, query, sem):
                """Return every product on the store's result page for *query*."""
                url = store["url"].replace(f"={encoded_query}", f"={_urlparse.quote_plus(query)}")
                content, error = _scrape_content(store, url, sem)
                if error:
                    raise RuntimeError(error)
                return _parse_content(store["name"], content, "")

            def _checked_result(store, raw, eff_query, read_products):
                """Return the worker's result, reporting pages that cannot be read."""
                if raw:
                    _m.mark_store_readable(store["name"])
                elif not _m.store_is_readable(store["name"], read_products):
                    return store["name"], [], eff_query, _m.UNREADABLE_STORE_ERROR
                return store["name"], raw or [], eff_query, None

            def _direct_search(store, direct_call):
                """Search *store* with *direct_call(query)*, retrying punctuation variants."""
                raw = direct_call(game_query)
                eff_query = game_query

                # Apostrophe fallback (re-fetch with variant query)
                if not raw and any(ch in game_query for ch in _m.APOSTROPHE_VARIANTS):
                    for ap_char in _m.APOSTROPHE_VARIANTS:
                        mq = game_query
                        for ap2 in _m.APOSTROPHE_VARIANTS:
                            mq = mq.replace(ap2, ap_char)
                        if mq == game_query:
                            continue
                        raw = direct_call(mq)
                        if raw:
                            eff_query = mq
                            break

                # Colon fallback (re-fetch)
                if not raw and ":" in game_query:
                    qc = game_query.replace(":", "").strip()
                    if qc and qc != game_query:
                        raw = direct_call(qc)
                        if raw:
                            eff_query = qc

                # Dash fallback (re-fetch)
                if not raw and any(ch in game_query for ch in _m.DASH_VARIANTS):
                    qd = _m.strip_dash_variants(game_query)
                    if qd and qd != game_query:
                        raw = direct_call(qd)
                        if raw:
                            eff_query = qd

                return _checked_result(store, raw, eff_query, direct_call)

            # ── worker: all I/O + parsing for one store, returns isolated results ─
            def _store_worker(store, sem):
                sname = store["name"]
                # Which stores skip Firecrawl is decided by the registry in
                # BoardGame-Broke.py (DIRECT_SEARCH_FUNCS), and BGB_FORCE_FIRECRAWL can
                # pin one back at runtime.
                direct_call = _m.get_direct_search_func(sname)
                try:
                    if direct_call is not None:
                        return _direct_search(store, direct_call)

                    # --- Firecrawl path ---
                    saved = _m.saved_search_result(sname, game_query)
                    if saved is not None:
                        products, found_with = saved
                        return sname, products, found_with, None
                    # A Skroutz shop's list, once it costs less than searching Skroutz.
                    list_search = _m.skroutz_list_search(sname)
                    if list_search is not None:
                        result = _direct_search(store, list_search)
                    else:
                        result = _firecrawl_search(store, sem)
                    _, products, found_with, error = result
                    if error is None:
                        _m.save_search_result(sname, game_query, products, found_with)
                    return sname, products, found_with, error

                except Exception as exc:
                    return sname, [], game_query, str(exc)

            def _firecrawl_search(store, sem):
                """Search *store* through Firecrawl: (name, products, query used, error)."""
                sname = store["name"]
                read_products = lambda query: _firecrawl_store_products(store, query, sem)
                content, error = _scrape_content(store, store["url"], sem)
                if error:
                    return sname, [], game_query, error

                if not content:
                    return _checked_result(store, [], game_query, read_products)

                if sname in _m.SKROUTZ_STORES:
                    content = _with_more_skroutz_pages(store, content, sem)

                raw = _parse_content(sname, content, game_query)
                eff_query = game_query

                # Apostrophe fallback (reparse same fetched content)
                if not raw and any(ch in game_query for ch in _m.APOSTROPHE_VARIANTS):
                    for ap_char in _m.APOSTROPHE_VARIANTS:
                        mq = game_query
                        for ap2 in _m.APOSTROPHE_VARIANTS:
                            mq = mq.replace(ap2, ap_char)
                        if mq == game_query:
                            continue
                        raw = _parse_content(sname, content, mq)
                        if raw:
                            eff_query = mq
                            break

                # Colon fallback (reparse)
                if not raw and ":" in game_query:
                    qc = game_query.replace(":", "").strip()
                    if qc and qc != game_query:
                        raw = _parse_content(sname, content, qc)
                        if raw:
                            eff_query = qc

                # Dash fallback (reparse; The Game Rules always re-fetches)
                if not raw and any(ch in game_query for ch in _m.DASH_VARIANTS):
                    qd = _m.strip_dash_variants(game_query)
                    if qd and qd != game_query:
                        retry_content = content
                        if sname == "The Game Rules":
                            retry_url = (
                                "https://www.thegamerules.com/index.php?route=product/search"
                                f"&search={_urlparse.quote_plus(qd)}&description=true"
                            )
                            with sem:
                                rr, re = _m.scrape_with_retry(
                                    _m.app, retry_url, sname,
                                    max_retries=1, use_html_fallback=True,
                                )
                            if not re and rr:
                                rh = rr.html     if hasattr(rr, "html")     and rr.html     else ""
                                rm = rr.markdown if hasattr(rr, "markdown") and rr.markdown else ""
                                if rh or rm:
                                    retry_content = rh + rm
                        raw = _parse_content(sname, retry_content, qd)
                        if raw:
                            eff_query = qd

                return _checked_result(store, raw, eff_query, read_products)

            # ── Show all active stores as "searching…" upfront ────────────────────
            for store in stores:
                ph = store_placeholders.get(store["name"])
                if ph:
                    ph.markdown(
                        f"<div class='progress-store'>🔎 <strong>{store['name']}</strong> — searching…</div>",
                        unsafe_allow_html=True,
                    )

            # ── Parallel fetch helper, reused for all rounds ──────────────────────
            def _run_round(round_stores, is_final_retry=False):
                _failed = []
                with ThreadPoolExecutor(max_workers=8) as executor:
                    futures = {
                        executor.submit(_store_worker, store, firecrawl_sem): store
                        for store in round_stores
                    }
                    for f in _as_completed(futures):
                        store  = futures[f]
                        sname  = store["name"]
                        ph     = store_placeholders.get(sname)
                        try:
                            _, products, eff_query, error = f.result()
                        except Exception as exc:
                            error     = str(exc)
                            products  = []
                            eff_query = game_query
                        if error == _m.UNREADABLE_STORE_ERROR:
                            # Retrying can't help, and would spend Firecrawl credits.
                            combined_data["store_stats"][sname] = {"error": error}
                            if ph:
                                ph.markdown(
                                    f"<div class='progress-store progress-store-error'>"
                                    f"❌ <strong>{sname}</strong> — results could not be read</div>",
                                    unsafe_allow_html=True,
                                )
                        elif error:
                            _failed.append(store)
                            combined_data["store_stats"][sname] = {"error": error[:200]}
                            if ph:
                                if is_final_retry:
                                    ph.markdown(
                                        f"<div class='progress-store progress-store-error'>"
                                        f"❌ <strong>{sname}</strong> — failed after 3 attempts</div>",
                                        unsafe_allow_html=True,
                                    )
                                else:
                                    ph.markdown(
                                        f"<div class='progress-store progress-store-error'>"
                                        f"❌ <strong>{sname}</strong> — error (retrying later…)</div>",
                                        unsafe_allow_html=True,
                                    )
                        else:
                            seen_urls = {
                                item["url"] for item in combined_data["all_results"]
                                if item.get("store") == sname and item.get("url")
                            }
                            a, e = _add_products(sname, products, eff_query, seen_urls)
                            combined_data["store_stats"][sname] = {"total": a, "exact": e}
                            if ph:
                                if a > 0:
                                    ph.markdown(
                                        f"<div class='progress-store progress-store-done'>"
                                        f"✅ <strong>{sname}</strong> — {a} result(s) found ({e} exact)</div>",
                                        unsafe_allow_html=True,
                                    )
                                else:
                                    ph.markdown(
                                        f"<div class='progress-store progress-store-done'>"
                                        f"✅ <strong>{sname}</strong> — 0 results</div>",
                                        unsafe_allow_html=True,
                                    )
                return _failed

            # ── Round 1: all stores in parallel ──────────────────────────────────
            failed_stores = _run_round(stores, is_final_retry=False)

            # ── Rounds 2 & 3: retry failed stores ────────────────────────────────
            for retry_num in range(1, 3):
                if not failed_stores:
                    break
                for store in failed_stores:
                    ph = store_placeholders.get(store["name"])
                    if ph:
                        label = "retrying (1 more after this)…" if retry_num == 1 else "final retry…"
                        ph.markdown(
                            f"<div class='progress-store progress-store-error'>"
                            f"⏳ <strong>{store['name']}</strong> — {label}</div>",
                            unsafe_allow_html=True,
                        )
                failed_stores = _run_round(failed_stores, is_final_retry=(retry_num == 2))

            # ── Final sort ────────────────────────────────────────────────────────
            combined_data["exact_matches"].sort(key=lambda x: (not x["in_stock"], _m.price_sort_value(x.get("price"))))
            combined_data["all_results"].sort(key=lambda x: (not x["in_stock"], _m.price_sort_value(x.get("price"))))
            return combined_data


        with spinner_ph:
            with st.spinner("Searching across selected stores... this may take a while"):
                results = _search_with_live_updates(current_query, active_stores)



        # Clear the live progress area after completion
        spinner_ph.empty()
        # progress_header.empty()
        for ph in store_placeholders.values():
            ph.empty()

        # Links clicks back to this search and records what each store offered.
        search_id = uuid.uuid4().hex
        store_summary = {}
        if isinstance(results, dict):
            results["search_id"] = search_id
            store_summary = summarize_store_results(
                results.get("exact_matches", []),
                results.get("all_results", []),
                _mod.price_sort_value,
            )
            results["cheapest_in_stock_price"] = store_summary["cheapest_in_stock_price"]

        st.session_state.results = results
        st.session_state.search_in_progress = False

        duration_ms = int((datetime.utcnow() - search_start_ts).total_seconds() * 1000)
        store_stats = results.get("store_stats", {}) if isinstance(results, dict) else {}
        error_stores = [store for store, stats in store_stats.items() if isinstance(stats, dict) and "error" in stats]
        exact_count = len(results.get("exact_matches", [])) if isinstance(results, dict) else 0
        all_count = len(results.get("all_results", [])) if isinstance(results, dict) else 0

        log_usage_event(
            "search",
            query=current_query,
            search_id=search_id,
            status="completed",
            duration_ms=duration_ms,
            exact_match_count=exact_count,
            total_result_count=all_count,
            store_error_count=len(error_stores),
            stores_with_errors=error_stores,
            selected_store_count=len(active_stores),
            **store_summary,
        )


# ── Display results ───────────────────────────────────────────────────────────
if not st.session_state.get("search_in_progress", False):
    data = st.session_state.results
else:
    data = None



with results_panel.container():
    if data:
        exact_matches = data.get("exact_matches", [])
        all_results = data.get("all_results", [])
        store_stats = data.get("store_stats", {})

        # Derive partial matches
        exact_urls = {item["url"] for item in exact_matches}
        partial_matches = [item for item in all_results if item["url"] not in exact_urls]

        click_context = {
            "search_id": data.get("search_id"),
            "query": data.get("search_term"),
            "cheapest_price": data.get("cheapest_in_stock_price"),
        }

        # Best price (in-stock exact matches first, then all in-stock)
        in_stock_exact = [x for x in exact_matches if x["in_stock"]]
        in_stock_all = [x for x in all_results if x["in_stock"]]
        # best_item = in_stock_exact[0] if in_stock_exact else (in_stock_all[0] if in_stock_all else None)
        best_item = in_stock_exact[0] if in_stock_exact else None
        best_price_str = format_price_display(best_item.get("price")) if best_item else "N/A"

        total_stores = len(store_stats)

        # ── Overview metrics ──────────────────────────────────────────────────────
        st.markdown("---")
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("🏪 Stores Searched", total_stores)
        m2.metric("🎯 Exact Matches", len(exact_matches))
        m3.metric("🔍 Partial Matches", len(partial_matches))
        m4.metric("💰 Best Price", best_price_str)

        # ── Single export action for all results ─────────────────────────────────
        pdf_bytes = build_results_pdf(st.session_state.query, exact_matches, partial_matches, click_context)
        if pdf_bytes:
            st.download_button(
                "📄 Download PDF Results",
                data=pdf_bytes,
                file_name=f"boardgame-broke-{st.session_state.query.strip().replace(' ', '-')}.pdf",
                mime="application/pdf",
                use_container_width=False,
            )
        else:
            st.warning("PDF export requires the `reportlab` package.")

        # ── Exact Matches ─────────────────────────────────────────────────────────
        st.markdown('<div class="section-header">🎯 Exact Matches</div>', unsafe_allow_html=True)

        if exact_matches:
            st.markdown(build_html_table(exact_matches, "exact", click_context), unsafe_allow_html=True)
        else:
            st.markdown("<p style='color:#B8A898; font-style:italic;'>No exact matches found for this title.</p>", unsafe_allow_html=True)

        # ── Partial Matches ───────────────────────────────────────────────────────
        st.markdown('<div class="section-header">🔍 Partial Matches</div>', unsafe_allow_html=True)

        if partial_matches:
            st.markdown(build_html_table(partial_matches, "partial", click_context), unsafe_allow_html=True)
        else:
            st.markdown("<p style='color:#B8A898; font-style:italic;'>No partial matches found.</p>", unsafe_allow_html=True)

        # ── Store coverage detail (collapsible) ───────────────────────────────────
        with st.expander("📊 Store Coverage Details", expanded=False):
            for store, stats in store_stats.items():
                if "error" in stats:
                    st.markdown(
                        f"<span style='color:#E07070;'>❌ **{store}** — {stats['error'][:80]}</span>",
                        unsafe_allow_html=True,
                    )
                else:
                    st.markdown(
                        f"<span style='color:#A0D8B0;'>✅ **{store}** — {stats['total']} items found ({stats['exact']} exact)</span>",
                        unsafe_allow_html=True,
                    )
