import logging
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone

import pandas as pd
import yfinance as yf

os.system("")

# --- TERMINAL FARBEN (ANSI CODES - FETT & LEUCHTEND) ---
FARBE_GRUEN = "\033[1;92m"
FARBE_ROT = "\033[1;91m"
FARBE_GELB = "\033[1;93m"
FARBE_RESET = "\033[0m"

# --- KONFIGURATION ---
TELEGRAM_TOKEN = "9290550997:AAGxSfWwmTTXKrwiKgdBfL6jJK37MjOVhTk"
# Mehrere Chat-IDs einfach eintragen, z. B.:
# CHAT_IDS = ["-1005824665159", "-1005778665629"]
CHAT_IDS = ["-1005824665159", "-1005778665629"]

YFINANCE_AKTIV = True
ZEIGE_ANZEIGE_JEDEN_ZYKLUS = True
PRUEF_INTERVALL = 60          # Sekunden zwischen den Zyklen
STOP_DATEI = "STOP_SIGNAL_BOT.txt"

# Indikator-Parameter (EuroBorsa Multi-Timeframe)
SMA_4H_PERIODE = 50
SMA_1H_PERIODE = 20
RSI_PERIODE = 14
ATR_PERIODE = 14
RSI_PULLBACK_MAX = 35.0
RSI_LONG_MAX = 75.0
RSI_SHORT_MIN = 25.0
PULLBACK_4H_PUFFER = 0.98     # Max. 2 % unter 4H SMA 50 für RSI-Rebound

SYMBOLE = {
    "Gold (USD)": {
        "yf_symbol": "GC=F",
        "atr_sl_mult": 1.5,
        "atr_tp_mult": 3.0,
    },
    "EUR/USD": {
        "yf_symbol": "EURUSD=X",
        "atr_sl_mult": 1.5,
        "atr_tp_mult": 3.0,
    },
    "OIL": {
        "yf_symbol": "CL=F",
        "atr_sl_mult": 2.0,
        "atr_tp_mult": 4.0,
    },
    "US100": {
        "yf_symbol": "NQ=F",
        "atr_sl_mult": 1.5,
        "atr_tp_mult": 3.0,
    },
    "Bitcoin": {
        "yf_symbol": "BTC-USD",
        "atr_sl_mult": 2.0,
        "atr_tp_mult": 4.0,
    },
}


class FarbStreamHandler(logging.StreamHandler):
    def emit(self, record):
        msg = self.format(record)
        stil = getattr(record, "stil", "normal")
        if stil == "long":
            msg = f"{FARBE_GRUEN}{msg}{FARBE_RESET}"
        elif stil == "short":
            msg = f"{FARBE_ROT}{msg}{FARBE_RESET}"
        elif stil == "warnung":
            msg = f"{FARBE_GELB}{msg}{FARBE_RESET}"
        stream = self.stream
        stream.write(msg + self.terminator)
        self.flush()


logger = logging.getLogger("EuroBorsaSignalBot")
logger.setLevel(logging.INFO)
logger.handlers.clear()
logger.addHandler(logging.FileHandler("bot_log_euroborsa_signale.txt", encoding="utf-8"))
logger.addHandler(FarbStreamHandler(sys.stdout))
formatter = logging.Formatter("%(asctime)s | %(message)s")
for h in logger.handlers:
    h.setFormatter(formatter)


def log(nachricht, stil="normal"):
    logger.info(nachricht, extra={"stil": stil})


LETZTES_TELEGRAM_SIGNAL = {}


def env_laden():
    pfad = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    werte = {}
    if os.path.exists(pfad):
        with open(pfad, encoding="utf-8") as f:
            for zeile in f:
                zeile = zeile.strip()
                if zeile and not zeile.startswith("#") and "=" in zeile:
                    k, v = zeile.split("=", 1)
                    werte[k.strip()] = v.strip().strip('"').strip("'")
    return werte


def chat_ids_parsen(roh_wert, fallback_liste=None):
    ergebnis = []
    if isinstance(roh_wert, (list, tuple, set)):
        quellen = list(roh_wert)
    elif isinstance(roh_wert, str):
        quellen = roh_wert.replace(";", ",").split(",")
    else:
        quellen = []

    for eintrag in quellen:
        cid = str(eintrag).strip().strip('"').strip("'")
        if cid and cid not in ergebnis:
            ergebnis.append(cid)

    if not ergebnis and fallback_liste:
        for eintrag in fallback_liste:
            cid = str(eintrag).strip().strip('"').strip("'")
            if cid and cid not in ergebnis:
                ergebnis.append(cid)

    return ergebnis


_env = env_laden()
TELEGRAM_TOKEN = _env.get("TELEGRAM_TOKEN", TELEGRAM_TOKEN)
_env_chat_wert = _env.get("CHAT_IDS") or _env.get("CHAT_ID")
ZIEL_CHAT_IDS = chat_ids_parsen(_env_chat_wert, CHAT_IDS)


def telegram(text, chat_ids=None):
    empfaenger = chat_ids_parsen(chat_ids) if chat_ids is not None else ZIEL_CHAT_IDS
    if not TELEGRAM_TOKEN or not empfaenger:
        return

    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    for chat_id in empfaenger:
        try:
            daten = urllib.parse.urlencode({"chat_id": chat_id, "text": text}).encode("utf-8")
            urllib.request.urlopen(urllib.request.Request(url, data=daten), timeout=10)
        except Exception as e:
            log(f"Telegram-Fehler an Chat-ID {chat_id} ({type(e).__name__}) - Token und Chat-ID prüfen", "warnung")


def yf_kerzen_holen(yf_symbol, intervall="1h"):
    try:
        df = yf.download(yf_symbol, period="60d", interval=intervall, progress=False)
        if df is None or df.empty:
            return None
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)
        df = df.rename(columns={
            "Open": "open",
            "High": "high",
            "Low": "low",
            "Close": "close",
            "Volume": "tick_volume",
        })
        df = df.reset_index()
        zeit_spalte = "Datetime" if "Datetime" in df.columns else "Date"
        df["time"] = pd.to_datetime(df[zeit_spalte])
        if len(df) < 65:
            return None
        return df.iloc[:-1].reset_index(drop=True)
    except Exception:
        return None


def berechne_rsi(series, window=14):
    delta = series.diff()
    gain = delta.where(delta > 0, 0.0).rolling(window=window).mean()
    loss = (-delta.where(delta < 0, 0.0)).rolling(window=window).mean()
    rs = gain / loss.replace(0, pd.NA)
    rsi = 100.0 - (100.0 / (1.0 + rs))
    return rsi.fillna(50.0)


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


def signal_aus_dataframes(df_1h, df_4h):
    if df_1h is None or df_4h is None:
        return None

    df_4h = df_4h.copy()
    df_1h = df_1h.copy()
    df_4h["sma_50"] = df_4h["close"].rolling(window=SMA_4H_PERIODE).mean()
    df_1h["sma_20"] = df_1h["close"].rolling(window=SMA_1H_PERIODE).mean()
    df_1h["rsi"] = berechne_rsi(df_1h["close"], RSI_PERIODE)
    df_1h["atr"] = berechne_atr(df_1h, ATR_PERIODE)

    if df_4h["sma_50"].isna().iloc[-1] or df_1h["atr"].isna().iloc[-1]:
        return None

    preis_4h = float(df_4h["close"].iloc[-1])
    sma_4h = float(df_4h["sma_50"].iloc[-1])
    trend_4h_long = preis_4h > sma_4h
    trend_4h_short = preis_4h < sma_4h

    preis_1h = float(df_1h["close"].iloc[-1])
    sma_1h = float(df_1h["sma_20"].iloc[-1])
    rsi_1h = float(df_1h["rsi"].iloc[-1])
    atr_1h = float(df_1h["atr"].iloc[-1])

    trend_long_setup = trend_4h_long and (preis_1h > sma_1h) and (rsi_1h < RSI_LONG_MAX)
    pullback_long_setup = (rsi_1h <= RSI_PULLBACK_MAX) and (preis_4h >= sma_4h * PULLBACK_4H_PUFFER)
    erfuellt_short = trend_4h_short and (preis_1h < sma_1h) and (rsi_1h > RSI_SHORT_MIN)

    richtung = 0
    setup_label = "NEUTRAL"
    if trend_long_setup or pullback_long_setup:
        richtung = 1
        setup_label = "PULLBACK/RSI (STEIGEND)" if (pullback_long_setup and not trend_long_setup) else "TREND/LONG (STEIGEND)"
    elif erfuellt_short:
        richtung = -1
        setup_label = "TREND/SHORT (FALLEND)"

    return {
        "richtung": richtung,
        "setup": setup_label,
        "close_1h": preis_1h,
        "rsi_1h": rsi_1h,
        "atr_1h": atr_1h,
        "trend_4h_long": trend_4h_long,
        "kerze_zeit": df_1h["time"].iloc[-1],
    }


def signal_berechnen(cfg):
    if not YFINANCE_AKTIV or not cfg.get("yf_symbol"):
        return None
    df_1h = yf_kerzen_holen(cfg["yf_symbol"], intervall="1h")
    df_4h = yf_kerzen_holen(cfg["yf_symbol"], intervall="4h")
    res = signal_aus_dataframes(df_1h, df_4h)
    if res is not None:
        res["quelle"] = f"yfinance ({cfg['yf_symbol']})"
        return res
    return None


def anzeige_ausgeben(asset_name, sig):
    richtung = sig["richtung"]
    if richtung == 1:
        richtung_txt, stil, pfeil = "STEIGEND / LONG (KAUFEN)", "long", "🟢"
    elif richtung == -1:
        richtung_txt, stil, pfeil = "FALLEND / SHORT (VERKAUFEN)", "short", "🔴"
    else:
        richtung_txt, stil, pfeil = "NEUTRAL / KEIN SIGNAL", "normal", "⚪"

    trend_4h = "STEIGEND (über SMA50)" if sig["trend_4h_long"] else "FALLEND (unter SMA50)"
    log(
        f"[SIGNAL-SCAN] {pfeil} {asset_name} [{sig['quelle']}] | "
        f"Richtung: {richtung_txt} ({sig['setup']}) | Kurs 1H: {sig['close_1h']:.4f} | "
        f"4H: {trend_4h} | RSI: {sig['rsi_1h']:.1f}",
        stil,
    )


def signal_melden(asset_name, cfg, sig):
    richtung = sig["richtung"]
    if richtung == 0:
        return
    if richtung == 1:
        aktion_txt, stil, emoji = "KAUFEN / LONG (STEIGEND)", "long", "🟢"
        sl = sig["close_1h"] - (cfg["atr_sl_mult"] * sig["atr_1h"])
        tp = sig["close_1h"] + (cfg["atr_tp_mult"] * sig["atr_1h"])
    else:
        aktion_txt, stil, emoji = "VERKAUFEN / SHORT (FALLEND)", "short", "🔴"
        sl = sig["close_1h"] + (cfg["atr_sl_mult"] * sig["atr_1h"])
        tp = sig["close_1h"] - (cfg["atr_tp_mult"] * sig["atr_1h"])

    log(
        f"SIGNAL [{sig['setup']}] {aktion_txt} {asset_name} [{sig['quelle']}] | "
        f"Kurs: {sig['close_1h']:.4f} | SL-Richtwert: {sl:.4f} | TP-Richtwert: {tp:.4f} | RSI: {sig['rsi_1h']:.1f}",
        stil,
    )

    signatur = (str(sig["kerze_zeit"]), richtung, sig["setup"])
    if LETZTES_TELEGRAM_SIGNAL.get(asset_name) != signatur:
        LETZTES_TELEGRAM_SIGNAL[asset_name] = signatur
        trend_txt = "BULLISCH 📈" if sig["trend_4h_long"] else "BÄRISCH 📉"
        telegram(
            f"{emoji} EUROBORSA SIGNAL ({sig['setup']})\n"
            f"Asset: {asset_name} [{sig['quelle']}]\n"
            f"Richtung: {aktion_txt}\n"
            f"4H-Trend: {trend_txt} | 1H-RSI: {sig['rsi_1h']:.1f}\n"
            f"Kurs: {sig['close_1h']:.4f}\n"
            f"SL-Richtwert: {sl:.4f}\n"
            f"TP-Richtwert: {tp:.4f}"
        )


def main():
    aktive_symbole = {}
    for asset_name, cfg in SYMBOLE.items():
        if cfg.get("yf_symbol"):
            aktive_symbole[asset_name] = dict(cfg)
        else:
            log(f"Hinweis: '{asset_name}' hat kein yf_symbol, überspringe.", "warnung")

    if not aktive_symbole:
        log("Keines der konfigurierten Symbole verfügbar. Abbruch.", "warnung")
        return

    jetzt_start = datetime.now(timezone.utc)
    log(
        f"EuroBorsa-Signal-Bot gestartet ({jetzt_start.strftime('%Y-%m-%d %H:%M UTC')}) | "
        f"Symbole: {list(aktive_symbole.keys())} | Chats: {len(ZIEL_CHAT_IDS)}",
        "long",
    )
    telegram(
        f"🤖 EuroBorsa Signal-Bot gestartet\n"
        f"Märkte: {', '.join(aktive_symbole.keys())}\n"
        f"Aktive Chat-IDs: {len(ZIEL_CHAT_IDS)}"
    )

    letzte_kerze = {k: None for k in aktive_symbole}

    try:
        while True:
            if os.path.exists(STOP_DATEI):
                log("STOP-Datei gefunden: beende Signal-Bot", "warnung")
                os.remove(STOP_DATEI)
                telegram("🤖 EuroBorsa Signal-Bot wurde per STOP-Datei beendet.")
                break

            for asset_name, cfg in aktive_symbole.items():
                sig = signal_berechnen(cfg)
                if sig is None:
                    continue

                if ZEIGE_ANZEIGE_JEDEN_ZYKLUS:
                    anzeige_ausgeben(asset_name, sig)

                if sig["kerze_zeit"] != letzte_kerze[asset_name]:
                    letzte_kerze[asset_name] = sig["kerze_zeit"]
                    if sig["richtung"] != 0:
                        signal_melden(asset_name, cfg, sig)

            time.sleep(PRUEF_INTERVALL)
    except KeyboardInterrupt:
        log("Signal-Bot manuell gestoppt", "warnung")


if __name__ == "__main__":
    main()
