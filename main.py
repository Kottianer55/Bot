import logging
import os
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer

import pandas as pd
import yfinance as yf

# --- TERMINAL FARBEN ---
FARBE_GRUEN = "\033[1;92m"
FARBE_ROT = "\033[1;91m"
FARBE_GELB = "\033[1;93m"
FARBE_RESET = "\033[0m"

# --- KONFIGURATION ---
# Der Token wird NICHT ins Skript geschrieben, sondern bei Render unter "Environment" eingetragen.
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "").strip()
STANDARD_CHAT_IDS = "6637031003,-1005778665629"   # privater Chat, Euroborsa Kanal
ZIEL_CHAT_IDS = [
    c.strip().strip('"').strip("'")
    for c in (os.environ.get("CHAT_IDS") or STANDARD_CHAT_IDS).replace(";", ",").split(",")
    if c.strip()
]

ZEIGE_ANZEIGE_JEDEN_ZYKLUS = True
PRUEF_INTERVALL = 60
STOP_DATEI = "STOP_SIGNAL_BOT.txt"

# Indikator-Parameter
SMA_4H_PERIODE = 50
SMA_1H_PERIODE = 20
RSI_PERIODE = 14
ATR_PERIODE = 14
RSI_PULLBACK_MAX = 35.0
RSI_LONG_MAX = 75.0
RSI_SHORT_MIN = 25.0
PULLBACK_4H_PUFFER = 0.98

SYMBOLE = {
    "Gold (USD)": {"yf_symbol": "GC=F", "atr_sl_mult": 1.5, "atr_tp_mult": 3.0},
    "EUR/USD": {"yf_symbol": "EURUSD=X", "atr_sl_mult": 1.5, "atr_tp_mult": 3.0},
    "OIL": {"yf_symbol": "CL=F", "atr_sl_mult": 2.0, "atr_tp_mult": 4.0},
    "US100": {"yf_symbol": "NQ=F", "atr_sl_mult": 1.5, "atr_tp_mult": 3.0},
    "Bitcoin": {"yf_symbol": "BTC-USD", "atr_sl_mult": 2.0, "atr_tp_mult": 4.0},
}


class FarbStreamHandler(logging.StreamHandler):
    def emit(self, record):
        msg = self.format(record)
        farbe = {"long": FARBE_GRUEN, "short": FARBE_ROT, "warnung": FARBE_GELB}.get(
            getattr(record, "stil", "normal")
        )
        if farbe:
            msg = f"{farbe}{msg}{FARBE_RESET}"
        self.stream.write(msg + self.terminator)
        self.flush()


logger = logging.getLogger("EuroBorsaSignalBot")
logger.setLevel(logging.INFO)
logger.handlers.clear()
logger.addHandler(logging.FileHandler("bot_log_euroborsa_signale.txt", encoding="utf-8"))
logger.addHandler(FarbStreamHandler(sys.stdout))
for h in logger.handlers:
    h.setFormatter(logging.Formatter("%(asctime)s | %(message)s"))


def log(nachricht, stil="normal"):
    logger.info(nachricht, extra={"stil": stil})


LETZTES_TELEGRAM_SIGNAL = {}


def telegram(text):
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    for chat_id in ZIEL_CHAT_IDS:
        try:
            daten = urllib.parse.urlencode({"chat_id": chat_id, "text": text}).encode("utf-8")
            with urllib.request.urlopen(url, data=daten, timeout=10):
                log(f"Telegram gesendet an {chat_id}")
        except urllib.error.HTTPError as e:
            grund = e.read().decode("utf-8", "replace")
            log(f"Telegram-Fehler an {chat_id}: {grund}", "warnung")
        except Exception as e:
            log(f"Telegram-Fehler an {chat_id}: {type(e).__name__}", "warnung")


def yf_kerzen_holen(yf_symbol, intervall="1h"):
    try:
        df = yf.download(yf_symbol, period="60d", interval=intervall, progress=False)
        if df is None or df.empty:
            return None
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)
        df = df.rename(columns={"Open": "open", "High": "high", "Low": "low",
                                "Close": "close", "Volume": "tick_volume"})
        df = df.reset_index()
        zeit_spalte = "Datetime" if "Datetime" in df.columns else "Date"
        df["time"] = pd.to_datetime(df[zeit_spalte])
        if len(df) < 65:
            return None
        return df.iloc[:-1].reset_index(drop=True)
    except Exception as e:
        log(f"Kursdaten-Fehler {yf_symbol}: {type(e).__name__}", "warnung")
        return None


def berechne_rsi(series, window=14):
    delta = series.diff()
    gain = delta.where(delta > 0, 0.0).rolling(window=window).mean()
    loss = (-delta.where(delta < 0, 0.0)).rolling(window=window).mean()
    rs = gain / loss.replace(0, float("nan"))
    return (100.0 - (100.0 / (1.0 + rs))).fillna(50.0)


def berechne_atr(df, window=14):
    tr = pd.concat(
        [
            df["high"] - df["low"],
            (df["high"] - df["close"].shift()).abs(),
            (df["low"] - df["close"].shift()).abs(),
        ],
        axis=1,
    ).max(axis=1)
    return tr.rolling(window=window).mean()


def signal_berechnen(cfg):
    df_1h = yf_kerzen_holen(cfg["yf_symbol"], "1h")
    df_4h = yf_kerzen_holen(cfg["yf_symbol"], "4h")
    if df_1h is None or df_4h is None:
        return None

    df_4h["sma_50"] = df_4h["close"].rolling(SMA_4H_PERIODE).mean()
    df_1h["sma_20"] = df_1h["close"].rolling(SMA_1H_PERIODE).mean()
    df_1h["rsi"] = berechne_rsi(df_1h["close"], RSI_PERIODE)
    df_1h["atr"] = berechne_atr(df_1h, ATR_PERIODE)
    if df_4h["sma_50"].isna().iloc[-1] or df_1h["atr"].isna().iloc[-1]:
        return None

    preis_4h = float(df_4h["close"].iloc[-1])
    sma_4h = float(df_4h["sma_50"].iloc[-1])
    preis_1h = float(df_1h["close"].iloc[-1])
    sma_1h = float(df_1h["sma_20"].iloc[-1])
    rsi_1h = float(df_1h["rsi"].iloc[-1])

    trend_long = preis_4h > sma_4h and preis_1h > sma_1h and rsi_1h < RSI_LONG_MAX
    pullback_long = rsi_1h <= RSI_PULLBACK_MAX and preis_4h >= sma_4h * PULLBACK_4H_PUFFER
    short = preis_4h < sma_4h and preis_1h < sma_1h and rsi_1h > RSI_SHORT_MIN

    richtung, setup = 0, "NEUTRAL"
    if trend_long or pullback_long:
        richtung = 1
        setup = "TREND/LONG (STEIGEND)" if trend_long else "PULLBACK/RSI (STEIGEND)"
    elif short:
        richtung, setup = -1, "TREND/SHORT (FALLEND)"

    return {
        "richtung": richtung,
        "setup": setup,
        "close_1h": preis_1h,
        "rsi_1h": rsi_1h,
        "atr_1h": float(df_1h["atr"].iloc[-1]),
        "trend_4h_long": preis_4h > sma_4h,
        "kerze_zeit": df_1h["time"].iloc[-1],
        "quelle": f"yfinance ({cfg['yf_symbol']})",
    }


def anzeige_ausgeben(asset_name, sig):
    text, stil = {
        1: ("🟢 STEIGEND / LONG", "long"),
        -1: ("🔴 FALLEND / SHORT", "short"),
        0: ("⚪ NEUTRAL", "normal"),
    }[sig["richtung"]]
    log(f"[SCAN] {asset_name}: {text} | Kurs {sig['close_1h']:.4f} | RSI {sig['rsi_1h']:.1f}", stil)


def signal_melden(asset_name, cfg, sig):
    richtung = sig["richtung"]
    signatur = (str(sig["kerze_zeit"]), richtung, sig["setup"])
    if richtung == 0 or LETZTES_TELEGRAM_SIGNAL.get(asset_name) == signatur:
        return
    LETZTES_TELEGRAM_SIGNAL[asset_name] = signatur

    emoji = "🟢" if richtung == 1 else "🔴"
    aktion = "KAUFEN / LONG (STEIGEND)" if richtung == 1 else "VERKAUFEN / SHORT (FALLEND)"
    sl = sig["close_1h"] - richtung * cfg["atr_sl_mult"] * sig["atr_1h"]
    tp = sig["close_1h"] + richtung * cfg["atr_tp_mult"] * sig["atr_1h"]
    trend = "BULLISCH 📈" if sig["trend_4h_long"] else "BÄRISCH 📉"
    telegram(
        f"{emoji} EUROBORSA SIGNAL ({sig['setup']})\n"
        f"Asset: {asset_name} [{sig['quelle']}]\n"
        f"Richtung: {aktion}\n"
        f"4H-Trend: {trend} | 1H-RSI: {sig['rsi_1h']:.1f}\n"
        f"Kurs: {sig['close_1h']:.4f}\n"
        f"SL-Richtwert: {sl:.4f}\n"
        f"TP-Richtwert: {tp:.4f}"
    )


class Lebenszeichen(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"OK")

    def do_HEAD(self):
        self.send_response(200)
        self.end_headers()

    def log_message(self, *args):
        pass


def webserver_starten():
    # Nur noetig, wenn das Skript bei Render als "Web Service" laeuft
    port = os.environ.get("PORT")
    if port:
        server = HTTPServer(("0.0.0.0", int(port)), Lebenszeichen)
        threading.Thread(target=server.serve_forever, daemon=True).start()


def main():
    if not TELEGRAM_TOKEN:
        log("TELEGRAM_TOKEN fehlt: bei Render unter Environment eintragen", "warnung")
        sys.exit(1)

    webserver_starten()
    jetzt = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    log(f"Signal-Bot gestartet ({jetzt}) | Chats: {ZIEL_CHAT_IDS}", "long")
    telegram(
        f"🤖 EuroBorsa Signal-Bot gestartet\n"
        f"Märkte: {', '.join(SYMBOLE)}\n"
        f"Aktive Chat-IDs: {len(ZIEL_CHAT_IDS)}"
    )

    letzte_kerze = {name: None for name in SYMBOLE}
    while True:
        if os.path.exists(STOP_DATEI):
            os.remove(STOP_DATEI)
            telegram("🤖 EuroBorsa Signal-Bot wurde per STOP-Datei beendet.")
            break

        for name, cfg in SYMBOLE.items():
            try:
                sig = signal_berechnen(cfg)
                if sig is None:
                    continue
                if ZEIGE_ANZEIGE_JEDEN_ZYKLUS:
                    anzeige_ausgeben(name, sig)
                if sig["kerze_zeit"] != letzte_kerze[name]:
                    letzte_kerze[name] = sig["kerze_zeit"]
                    signal_melden(name, cfg, sig)
            except Exception as e:
                log(f"Fehler bei {name}: {type(e).__name__}: {e}", "warnung")

        time.sleep(PRUEF_INTERVALL)


if __name__ == "__main__":
    main()
