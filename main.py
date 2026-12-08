import logging
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone

#import MetaTrader5 as mt5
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
CHAT_ID = "-1005824665159"
MAX_SLIPPAGE_PROZENT = 1.5
YFINANCE_FALLBACK_AKTIV = True
ZEIGE_NUR_ANZEIGE_JEDEN_ZYKLUS = True

# ---------- Betriebsmodus ----------
NUR_SIGNAL_MODUS = True       # True = erstmal nur Signale/Chart anzeigen & per Telegram senden (kein MT5-Kauf/Verkauf)
TRADEN = False                # Wird auf True gesetzt, sobald du NUR_SIGNAL_MODUS auf False stellst

# ---------- Handel & Risikomanagement (für späteren MT5-Handel) ----------
ANTEIL_PORTFOLIO = 0.10       # Positionswert = 10 % des Kontostands (falls FESTES_VOLUMEN = None)
FESTES_VOLUMEN = None         # Optional z. B. None für dynamisch oder Wert in Lots setzen
MAX_TAGESVERLUST = 0.10       # 10 % Tagesverlustlimit -> Positionen schließen & Pause bis Folgetag
FEIERABEND = (23, 59)         # Serverzeit (UTC): ab hier Positionen schließen, kein neuer Einstieg
MAX_SPREAD_PUNKTE = 120       # Maximaler Spread in Points (bei Bedarf anpassen)
PRUEF_INTERVALL = 60          # Sekunden zwischen den Zyklen
STOP_DATEI = "STOP_DAYTRADING.txt"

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
        "mt5_symbol": "XAUUSD",
        "yf_symbol": "GC=F",
        "kandidaten": ["XAUUSD", "GOLD", "XAUUSD.pro", "XAU/USD"],
        "magic": 20261201,
        "atr_sl_mult": 1.5,
        "atr_tp_mult": 3.0,
        "nur_anzeige": False,
    },
    "EUR/USD": {
        "mt5_symbol": "EURUSD",
        "yf_symbol": "EURUSD=X",
        "kandidaten": ["EURUSD", "EURUSD.pro", "EUR/USD"],
        "magic": 20261202,
        "atr_sl_mult": 1.5,
        "atr_tp_mult": 3.0,
        "nur_anzeige": False,
    },
    "OIL": {
        "mt5_symbol": "OIL",
        "yf_symbol": "CL=F",
        "kandidaten": ["OIL", "USOIL", "WTI", "WTI.cash", "XTIUSD", "BRENT", "UKOIL"],
        "magic": 20261203,
        "atr_sl_mult": 2.0,
        "atr_tp_mult": 4.0,
        "nur_anzeige": True,      # Nur Chart/Richtung anzeigen, kein MT5-Trade
    },
    "US100": {
        "mt5_symbol": "US100",
        "yf_symbol": "NQ=F",
        "kandidaten": ["US100", "USTEC", "USTEC.cash", "NDX", "NAS100", "NQ100"],
        "magic": 20261204,
        "atr_sl_mult": 1.5,
        "atr_tp_mult": 3.0,
        "nur_anzeige": True,      # Nur Chart/Richtung anzeigen, kein MT5-Trade
    },
    "Bitcoin": {
        "mt5_symbol": "BTCUSD",
        "yf_symbol": "BTC-USD",
        "kandidaten": ["BTCUSD", "BTC/USD", "BTCUSD.pro", "BITCOIN"],
        "magic": 20261205,
        "atr_sl_mult": 2.0,
        "atr_tp_mult": 4.0,
        "nur_anzeige": True,      # Nur Chart/Richtung anzeigen, kein MT5-Trade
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


logger = logging.getLogger("EuroBorsaMT5")
logger.setLevel(logging.INFO)
logger.handlers.clear()
logger.addHandler(logging.FileHandler("bot_log_euroborsa_mt5.txt", encoding="utf-8"))
logger.addHandler(FarbStreamHandler(sys.stdout))
formatter = logging.Formatter("%(asctime)s | %(message)s")
for h in logger.handlers:
    h.setFormatter(formatter)


def log(nachricht, stil="normal"):
    logger.info(nachricht, extra={"stil": stil})


SELBST_GESCHLOSSEN = set()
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


_env = env_laden()
TELEGRAM_TOKEN = _env.get("TELEGRAM_TOKEN", TELEGRAM_TOKEN)
CHAT_ID = _env.get("CHAT_ID", CHAT_ID)


def telegram(text):
    if not TELEGRAM_TOKEN or not CHAT_ID:
        return
    try:
        url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
        daten = urllib.parse.urlencode({"chat_id": CHAT_ID, "text": text}).encode("utf-8")
        urllib.request.urlopen(urllib.request.Request(url, data=daten), timeout=10)
    except Exception as e:
        log(f"Telegram-Fehler ({type(e).__name__}) - Token und Chat-ID prüfen", "warnung")


def symbol_aufloesen(cfg):
    kandidaten = []
    if cfg.get("mt5_symbol"):
        kandidaten.append(cfg["mt5_symbol"])
    for k in cfg.get("kandidaten", []):
        if k not in kandidaten:
            kandidaten.append(k)

    for sym in kandidaten:
        #if mt5.symbol_select(sym, True):
            return sym

    #alle = mt5.symbols_get() or []
    suchbegriffe = [s.upper().replace("/", "") for s in kandidaten]
    for s_info in alle:
        name_clean = s_info.name.upper().replace("/", "")
        if any(sb in name_clean for sb in suchbegriffe):
            #if mt5.symbol_select(s_info.name, True):
                return s_info.name
    return None


def mt5_kerzen_holen(mt5_symbol, timeframe, anzahl=300):
    kerzen = mt5.copy_rates_from_pos(mt5_symbol, timeframe, 0, anzahl)
    if kerzen is None or len(kerzen) < 60:
        return None
    df = pd.DataFrame(kerzen)
    df["time"] = pd.to_datetime(df["time"], unit="s")
    return df.iloc[:-1].reset_index(drop=True)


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
    res = None
    if cfg.get("mt5_symbol"):
        #df_1h = mt5_kerzen_holen(cfg["mt5_symbol"], mt5.TIMEFRAME_H1, 300)
        #df_4h = mt5_kerzen_holen(cfg["mt5_symbol"], mt5.TIMEFRAME_H4, 150)
        #res = signal_aus_dataframes(df_1h, df_4h)
        if res is not None:
            res["quelle"] = "MT5"
            return res

    if YFINANCE_FALLBACK_AKTIV and cfg.get("yf_symbol"):
        df_1h = yf_kerzen_holen(cfg["yf_symbol"], intervall="1h")
        df_4h = yf_kerzen_holen(cfg["yf_symbol"], intervall="4h")
        res = signal_aus_dataframes(df_1h, df_4h)
        if res is not None:
            res["quelle"] = f"yfinance ({cfg['yf_symbol']})"
            return res

    return None


def chart_anzeige_ausgeben(asset_name, sig):
    richtung = sig["richtung"]
    if richtung == 1:
        richtung_txt, stil, pfeil = "STEIGEND / LONG (KAUFEN)", "long", "🟢"
    elif richtung == -1:
        richtung_txt, stil, pfeil = "FALLEND / SHORT (VERKAUFEN)", "short", "🔴"
    else:
        richtung_txt, stil, pfeil = "NEUTRAL / KEIN SIGNAL", "normal", "⚪"

    trend_4h = "STEIGEND (über SMA50)" if sig["trend_4h_long"] else "FALLEND (unter SMA50)"
    log(
        f"[NUR SIGNAL / ANZEIGE] {pfeil} {asset_name} [{sig['quelle']}] | "
        f"Richtung: {richtung_txt} ({sig['setup']}) | Kurs 1H: {sig['close_1h']:.4f} | "
        f"4H: {trend_4h} | RSI: {sig['rsi_1h']:.1f}",
        stil,
    )


def signal_nur_melden(asset_name, cfg, sig):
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
        f"Kurs: {sig['close_1h']:.4f} | SL-Richtwert: {sl:.4f} | TP-Richtwert: {tp:.4f} | RSI: {sig['rsi_1h']:.1f} (kein MT5-Trade)",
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
            f"TP-Richtwert: {tp:.4f}\n"
            f"Hinweis: Reines Signal (kein MT5-Kauf/Verkauf)"
        )


def meine_position(mt5_symbol, magic):
    positionen = mt5.positions_get(symbol=mt5_symbol)
    if not positionen:
        return None
    for p in positionen:
        if p.magic == magic:
            return p
    return None


def richtung_von(pos):
    if pos is None:
        return 0
    return 1 if pos.type == mt5.POSITION_TYPE_BUY else -1


def deviation_punkte(mt5_symbol, preis):
    info = mt5.symbol_info(mt5_symbol)
    if not info or info.point <= 0:
        return 20
    return max(20, int(preis * MAX_SLIPPAGE_PROZENT / 100 / info.point))


def order_senden(request):
    for filling in (mt5.ORDER_FILLING_IOC, mt5.ORDER_FILLING_FOK, mt5.ORDER_FILLING_RETURN):
        request["type_filling"] = filling
        res = mt5.order_send(request)
        if res is None:
            log(f"order_send Fehler: {mt5.last_error()}", "warnung")
            continue
        if res.retcode == mt5.TRADE_RETCODE_DONE:
            return res
        if res.retcode != mt5.TRADE_RETCODE_INVALID_FILL:
            log(f"Order abgelehnt: {res.retcode} {res.comment}", "warnung")
            return None
    log("Order fehlgeschlagen (kein passender Filling-Modus)", "warnung")
    return None


def volumen_berechnen(mt5_symbol, preis):
    info = mt5.symbol_info(mt5_symbol)
    if FESTES_VOLUMEN is not None:
        vol = FESTES_VOLUMEN
    else:
        konto = mt5.account_info()
        if not info or not konto or info.trade_tick_size <= 0 or info.trade_tick_value <= 0:
            return info.volume_min if info else 0.01
        wert_pro_lot = preis / info.trade_tick_size * info.trade_tick_value
        if wert_pro_lot <= 0:
            return info.volume_min
        vol = (konto.equity * ANTEIL_PORTFOLIO) / wert_pro_lot

    step = info.volume_step if info.volume_step > 0 else 0.01
    vol = int(vol / step) * step
    return round(max(info.volume_min, min(vol, info.volume_max)), 3)


def oeffnen(asset_name, cfg, sig):
    if NUR_SIGNAL_MODUS or not TRADEN:
        signal_nur_melden(asset_name, cfg, sig)
        return

    if cfg.get("nur_anzeige"):
        chart_anzeige_ausgeben(asset_name, sig)
        return

    mt5_symbol = cfg["mt5_symbol"]
    magic = cfg["magic"]
    richtung = sig["richtung"]
    atr = sig["atr_1h"]
    letzter_close = sig["close_1h"]

    info = mt5.symbol_info(mt5_symbol)
    tick = mt5.symbol_info_tick(mt5_symbol)
    if not info or not tick or atr <= 0:
        return

    spread_punkte = (tick.ask - tick.bid) / info.point if info.point > 0 else 0
    if spread_punkte > MAX_SPREAD_PUNKTE:
        log(f"{asset_name} ({mt5_symbol}): Spread zu hoch ({spread_punkte:.0f} Points), kein Einstieg", "warnung")
        return

    preis = tick.ask if richtung == 1 else tick.bid
    abweichung = abs(preis - letzter_close) / letzter_close * 100
    if abweichung > MAX_SLIPPAGE_PROZENT:
        log(f"{asset_name}: Preis {preis} weicht {abweichung:.2f}% ab, kein Einstieg", "warnung")
        telegram(f"⚠️ {asset_name} ({mt5_symbol}): Kein Einstieg, Abweichung {abweichung:.2f}%.")
        return

    mindest = info.trade_stops_level * info.point * 1.5
    sl_abstand = max(cfg["atr_sl_mult"] * atr, mindest)
    tp_abstand = max(cfg["atr_tp_mult"] * atr, mindest)

    if richtung == 1:
        typ, name, stil = mt5.ORDER_TYPE_BUY, "KAUFEN / LONG", "long"
        sl, tp = preis - sl_abstand, preis + tp_abstand
    else:
        typ, name, stil = mt5.ORDER_TYPE_SELL, "VERKAUFEN / SHORT", "short"
        sl, tp = preis + sl_abstand, preis - tp_abstand

    sl, tp = round(sl, info.digits), round(tp, info.digits)
    vol = volumen_berechnen(mt5_symbol, preis)

    log(
        f"SIGNAL [{sig['setup']}] {name} {asset_name} ({mt5_symbol}) | "
        f"Vol: {vol} | Preis: {preis} | SL: {sl} | TP: {tp} | RSI: {sig['rsi_1h']:.1f}",
        stil,
    )

    request = {
        "action": mt5.TRADE_ACTION_DEAL,
        "symbol": mt5_symbol,
        "volume": vol,
        "type": typ,
        "price": preis,
        "sl": sl,
        "tp": tp,
        "deviation": deviation_punkte(mt5_symbol, preis),
        "magic": magic,
        "comment": "euroborsa_mt5",
        "type_time": mt5.ORDER_TIME_GTC,
    }
    res = order_senden(request)
    if res:
        log(f"Eröffnet ({name}), Ticket {res.order}, Preis {res.price}", stil)
        emoji = "🟢" if richtung == 1 else "🔴"
        trend_txt = "BULLISCH 📈" if sig["trend_4h_long"] else "BÄRISCH 📉"
        telegram(
            f"{emoji} EUROBORSA SIGNAL ({sig['setup']})\n"
            f"Asset: {asset_name} ({mt5_symbol})\n"
            f"Aktion: {name}\n"
            f"4H-Trend: {trend_txt} | 1H-RSI: {sig['rsi_1h']:.1f}\n"
            f"Menge: {vol} Lots\n"
            f"Preis: {res.price}\n"
            f"Stop-Loss: {sl}\n"
            f"Take-Profit: {tp}"
        )
    else:
        telegram(f"⚠️ Einstieg {name} {asset_name} ({mt5_symbol}) fehlgeschlagen.")


def schliessen(pos, grund):
    if NUR_SIGNAL_MODUS or not TRADEN:
        return True

    tick = mt5.symbol_info_tick(pos.symbol)
    if not tick:
        return False
    if pos.type == mt5.POSITION_TYPE_BUY:
        typ, preis, aktion_txt = mt5.ORDER_TYPE_SELL, tick.bid, "VERKAUFEN / SCHLIESSEN LONG"
    else:
        typ, preis, aktion_txt = mt5.ORDER_TYPE_BUY, tick.ask, "KAUFEN / SCHLIESSEN SHORT"

    stil = "short" if pos.profit < 0 else "long"
    log(f"{aktion_txt} ({grund}) {pos.symbol} | Vol: {pos.volume} | PnL: {pos.profit:+.2f}", stil)

    request = {
        "action": mt5.TRADE_ACTION_DEAL,
        "symbol": pos.symbol,
        "volume": pos.volume,
        "type": typ,
        "position": pos.ticket,
        "price": preis,
        "deviation": deviation_punkte(pos.symbol, preis),
        "magic": pos.magic,
        "comment": "euroborsa zu",
        "type_time": mt5.ORDER_TIME_GTC,
    }
    res = order_senden(request)
    if res:
        SELBST_GESCHLOSSEN.add(pos.ticket)
        waehrung = mt5.account_info().currency
        seite = "Long" if pos.type == mt5.POSITION_TYPE_BUY else "Short"
        telegram(
            f"⚪ Position geschlossen ({grund})\n"
            f"{pos.symbol} {seite}, Menge {pos.volume}\n"
            f"Preis ca. {res.price}\n"
            f"Gewinn/Verlust ca. {pos.profit:+.2f} {waehrung}"
        )
        return True

    telegram(f"⚠️ Schließen ({grund}) bei {pos.symbol} fehlgeschlagen - bitte in MT5 prüfen!")
    return False


def ausgang_melden(ticket, richtung, mt5_symbol):
    deals = mt5.history_deals_get(position=ticket)
    ausgang = None
    for d in deals or []:
        if d.entry == mt5.DEAL_ENTRY_OUT:
            ausgang = d
    seite = "Long" if richtung == 1 else "Short"
    if ausgang is None:
        log(f"Position {ticket} ({mt5_symbol}) wurde extern geschlossen", "warnung")
        telegram(f"⚠️ {mt5_symbol} {seite}: Position wurde extern geschlossen.")
        return

    ergebnis = ausgang.profit + ausgang.swap + ausgang.commission + ausgang.fee
    waehrung = mt5.account_info().currency
    if ausgang.reason == mt5.DEAL_REASON_TP:
        titel, emoji, stil = "TAKE-PROFIT erreicht", "🎯", "long"
    elif ausgang.reason == mt5.DEAL_REASON_SL:
        titel, emoji, stil = "Stop-Loss ausgelöst", "🛑", "short"
    else:
        titel, emoji, stil = "Position geschlossen", "⚪", "long" if ergebnis >= 0 else "short"

    log(f"{titel} | {mt5_symbol} {seite} | Kurs {ausgang.price} | {ergebnis:+.2f} {waehrung}", stil)
    telegram(f"{emoji} {titel}\n{mt5_symbol} {seite}\nKurs {ausgang.price}\nErgebnis {ergebnis:+.2f} {waehrung}")


def main():
    #if not mt5.initialize():
        #print("MT5-Verbindung fehlgeschlagen:", mt5.last_error())
        #return
#
    #konto = mt5.account_info()
    #if konto.trade_mode != mt5.ACCOUNT_TRADE_MODE_DEMO:
        #log("KEIN DEMOKONTO - Abbruch zur Sicherheit.", "warnung")
        #mt5.shutdown()
        #return

    aktive_symbole = {}
    for asset_name, cfg in SYMBOLE.items():
        cfg_aktiv = dict(cfg)
        gefunden = symbol_aufloesen(cfg)
        if gefunden:
            cfg_aktiv["mt5_symbol"] = gefunden
            aktive_symbole[asset_name] = cfg_aktiv
            if gefunden != cfg.get("mt5_symbol"):
                log(f"Symbol für {asset_name} automatisch auf '{gefunden}' gemappt.")
        elif (cfg.get("nur_anzeige") or NUR_SIGNAL_MODUS) and YFINANCE_FALLBACK_AKTIV and cfg.get("yf_symbol"):
            cfg_aktiv["mt5_symbol"] = None
            aktive_symbole[asset_name] = cfg_aktiv
            log(
                f"Hinweis: '{asset_name}' nicht in MT5 – läuft im Signal-/Anzeige-Modus über {cfg['yf_symbol']} (kein MT5-Trade).",
                "warnung",
            )
        else:
            log(f"Hinweis: Symbol für '{asset_name}' in MT5 nicht gefunden, überspringe.", "warnung")

    if not aktive_symbole:
        log("Keines der konfigurierten Symbole verfügbar. Abbruch.", "warnung")
        mt5.shutdown()
        return

    modus_aktiv = not (NUR_SIGNAL_MODUS or not TRADEN)
    #startwert = konto.equity
    #log(
        #f"EuroBorsa-MT5-Bot gestartet | Modus: {'NUR SIGNAL (kein MT5-Kauf/Verkauf)' if not modus_aktiv else 'AUTO-TRADING'} | "
        #f"Konto {konto.login} | Stand {startwert:.2f} {konto.currency} | Symbole: {list(aktive_symbole.keys())}",
        #"long",
    #)
    #telegram(
        #f"🤖 EuroBorsa Bot gestartet ({'NUR SIGNAL-MODUS' if not modus_aktiv else 'AUTO-TRADING'})\n"
        #f"Demokonto {konto.login}, Stand {startwert:.2f} {konto.currency}\n"
        #f"Märkte: {', '.join(aktive_symbole.keys())}"
    #)

    aktueller_tag = None
    #tag_start = startwert
    tag_gesperrt = False
    letzter_schliessversuch = 0

    letzte_kerze = {k: None for k in aktive_symbole}
    bekannt_ticket = {k: None for k in aktive_symbole}
    bekannt_richtung = {k: 0 for k in aktive_symbole}
    pause_richtung = {k: None for k in aktive_symbole}

    try:
        while True:
            if os.path.exists(STOP_DATEI):
                log("STOP-Datei gefunden: beende Bot", "warnung")
                if modus_aktiv:
                    for asset_name, cfg in aktive_symbole.items():
                        if not cfg.get("nur_anzeige") and cfg.get("mt5_symbol"):
                            pos = meine_position(cfg["mt5_symbol"], cfg["magic"])
                            if pos:
                                schliessen(pos, "STOP-Datei")
                os.remove(STOP_DATEI)
                telegram("🤖 Bot wurde per STOP-Datei beendet.")
                break

            #konto_jetzt = mt5.account_info()
            #equity = konto_jetzt.equity
            jetzt = datetime.now(timezone.utc)

            if jetzt.date() != aktueller_tag:
                equity = 10000
                aktueller_tag = jetzt.date()
                tag_start = equity
                tag_gesperrt = False
                pause_richtung = {k: None for k in aktive_symbole}
                log(f"Neuer Handelstag {aktueller_tag} | Konto {equity:.2f}")

            if modus_aktiv and not tag_gesperrt and equity < tag_start * (1.0 - MAX_TAGESVERLUST):
                tag_gesperrt = True
                log(f"Tagesverlust-Limit ({MAX_TAGESVERLUST:.0%}) erreicht: heute kein Handel mehr", "warnung")
                telegram(f"⏸ Tagesverlust-Limit ({MAX_TAGESVERLUST:.0%}) erreicht.")

            feierabend = (jetzt.hour, jetzt.minute) >= FEIERABEND

            for asset_name, cfg in aktive_symbole.items():
                sym = cfg.get("mt5_symbol")
                magic = cfg["magic"]
                nur_anzeige = bool(cfg.get("nur_anzeige")) or not modus_aktiv

                if modus_aktiv and not cfg.get("nur_anzeige") and sym:
                    pos = meine_position(sym, magic)

                    if bekannt_ticket[asset_name] and not pos and bekannt_ticket[asset_name] not in SELBST_GESCHLOSSEN:
                        pause_richtung[asset_name] = bekannt_richtung[asset_name]
                        ausgang_melden(bekannt_ticket[asset_name], bekannt_richtung[asset_name], sym)

                    bekannt_ticket[asset_name] = pos.ticket if pos else None
                    bekannt_richtung[asset_name] = richtung_von(pos)

                    if (feierabend or tag_gesperrt) and pos and (time.time() - letzter_schliessversuch > 60):
                        letzter_schliessversuch = time.time()
                        schliessen(pos, "Feierabend" if feierabend else "Tageslimit")

                sig = signal_berechnen(cfg)
                if sig is None:
                    continue

                if nur_anzeige and ZEIGE_NUR_ANZEIGE_JEDEN_ZYKLUS:
                    chart_anzeige_ausgeben(asset_name, sig)

                if sig["kerze_zeit"] != letzte_kerze[asset_name]:
                    letzte_kerze[asset_name] = sig["kerze_zeit"]
                    richtung = sig["richtung"]

                    if not modus_aktiv:
                        if richtung != 0:
                            signal_nur_melden(asset_name, cfg, sig)
                        continue

                    if cfg.get("nur_anzeige"):
                        continue

                    if pause_richtung[asset_name] is not None and richtung != pause_richtung[asset_name]:
                        pause_richtung[asset_name] = None

                    wunsch = 0 if (feierabend or tag_gesperrt) else richtung
                    if pause_richtung[asset_name] is not None and wunsch == pause_richtung[asset_name]:
                        wunsch = 0

                    pos = meine_position(sym, magic)
                    aktuell = richtung_von(pos)

                    if wunsch != aktuell and wunsch != 0:
                        if pos and not schliessen(pos, "Signalwechsel"):
                            continue
                        oeffnen(asset_name, cfg, sig)
                    elif wunsch == 0 and pos and (feierabend or tag_gesperrt):
                        schliessen(pos, "Feierabend/Limit")

            time.sleep(PRUEF_INTERVALL)
    except KeyboardInterrupt:
        log("Bot manuell gestoppt", "warnung")
    finally:
        mt5.shutdown()


if __name__ == "__main__":
    main()
