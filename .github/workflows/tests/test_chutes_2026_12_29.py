# -*- coding: utf-8 -*-
"""Tests du 2026-12-29 : détection des chutes de prix (≥ 50 % sur 30 séances max)
et chance de remontée à 60 % sur 1 an (exemple Stellantis 27/10 -> 17/11/2026)."""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

import agents_bourse as bp  # noqa: E402

PARIS_CLOSES = [3.713, 4.284, 4.223, 4.141, 4.240, 4.084, 4.159, 3.964, 4.019,
                3.971, 3.834, 3.713, 3.551, 3.513, 3.384, 3.320]
PARIS_DATES = ["2026-10-27", "2026-10-28", "2026-10-29", "2026-10-30", "2026-11-02",
               "2026-11-03", "2026-11-04", "2026-11-05", "2026-11-06", "2026-11-09",
               "2026-11-10", "2026-11-11", "2026-11-12", "2026-11-13", "2026-11-16",
               "2026-11-17"]

# Cours réels de GIL.DE (DMG MORI) : chute de 47,7 € à 22,6 € en décembre 2026.
GIL_CLOSES = ([47.0] * 40 + [47.5, 47.4, 47.5, 47.7, 47.3, 47.1, 46.7, 43.5, 37.6, 29.8,
              25.8, 25.9, 24.1, 24.6, 22.5, 22.0, 23.2, 21.7, 22.3, 22.5, 22.6])


def frame(closes, dates=None):
    closes = np.asarray(closes, dtype=float)
    if dates is None:
        index = pd.bdate_range(end=pd.Timestamp.now().normalize() - pd.Timedelta(days=3), periods=len(closes))
    else:
        index = pd.to_datetime(dates)
    return pd.DataFrame({
        "Open": closes,
        "High": closes * 1.01,
        "Low": closes * 0.99,
        "Close": closes,
        "Volume": np.full(len(closes), 100000),
    }, index=index)


def history_with_tail(closes, tail_dates, base=200, level=4.1):
    rng = np.random.default_rng(7)
    head = level + rng.normal(0.0, 0.01, base)
    dates = list(pd.bdate_range(end=pd.Timestamp(tail_dates[0]) - pd.Timedelta(days=1), periods=base).strftime("%Y-%m-%d")) + list(tail_dates)
    return frame(list(head) + list(closes), dates)


def walk(seed, n=400, drift=0.0, vol=0.02):
    rng = np.random.default_rng(seed)
    returns = rng.normal(drift, vol, n)
    return 10.0 * np.exp(np.cumsum(returns))


def test_defaults_are_fifty_percent_thirty_sessions_and_one_year():
    assert bp.CFG.drop_window_sessions == 30
    assert bp.CFG.drop_min_pct == 50.0
    assert bp.CFG.drop_horizon_sessions == 252
    assert bp.CFG.drop_win_probability == 0.60


def test_stellantis_drop_is_detected_only_with_an_explicit_lower_threshold():
    h = history_with_tail(PARIS_CLOSES, PARIS_DATES)
    assert bp.detect_drop(h) is None  # −22,5 % : sous le seuil par défaut de 50 %
    drop = bp.detect_drop(h, min_pct=20.0)
    assert drop is not None
    assert drop["start_date"] == "2026-10-28"
    assert drop["end_date"] == "2026-11-17"
    assert round(drop["start_price"], 3) == 4.284
    assert round(drop["end_price"], 3) == 3.320
    assert -23.0 < drop["change_pct"] < -22.0
    assert round(drop["high_price"], 3) == 4.284
    assert drop["window_sessions"] == 14


def test_crash_of_more_than_fifty_percent_in_fewer_than_thirty_sessions_is_detected():
    drop = bp.detect_drop(frame(GIL_CLOSES))
    assert drop is not None
    assert round(drop["start_price"], 1) == 47.7
    assert round(drop["end_price"], 1) == 22.6
    assert round(drop["change_pct"], 1) == -52.6
    assert 2 <= drop["window_sessions"] <= 30


def test_slow_drop_beyond_thirty_sessions_is_not_detected():
    down = list(np.linspace(100.0, 45.0, 41))  # −55 % en 40 séances
    h = frame(down)
    assert bp.detect_drop(h) is None
    drop = bp.detect_drop(h, window=40)
    assert drop is not None
    assert drop["window_sessions"] == 40
    assert round(drop["change_pct"], 1) == -55.0


def test_rising_or_small_drop_is_not_detected():
    rising = 10 + np.linspace(0, 2, 40)
    assert bp.detect_drop(frame(rising)) is None
    small = list(np.full(20, 10.0)) + [9.5]
    assert bp.detect_drop(frame(small)) is None


def test_short_history_is_ignored():
    assert bp.detect_drop(frame([10.0] * 10)) is None
    assert bp.detect_drop(pd.DataFrame()) is None


def test_threshold_and_window_are_configurable():
    closes = list(np.full(20, 10.0)) + [9.0]
    h = frame(closes)
    assert bp.detect_drop(h, window=10, min_pct=10.0) is not None
    assert bp.detect_drop(h, window=10, min_pct=11.0) is None


def test_drop_target_requires_ten_percent_net_after_tax_and_fees():
    # Règle 2026-12-30 : même exigence que le funnel pépite (10 % net après frais et impôts).
    target_pct = bp.drop_net_target_pct(10.0)
    price = 10.0
    net, net_pct = bp.net_gain(price * 1.01, price * (1 + target_pct / 100), bp.quantity_for(price))
    assert net > 0
    assert abs(net_pct - bp.CFG.min_net_gain_pct) < 0.01
    assert 13.0 < target_pct < 15.0


def test_chute_probability_gives_the_real_probability_of_ten_percent_net():
    h = frame(walk(seed=11, drift=-0.002, vol=0.02))
    res = bp.chute_probability(h, stop_pct=10.0)
    assert res is not None
    assert res["horizon"] == 252
    assert res["target_prob"] == 0.60
    assert res["target_pct"] == bp.drop_net_target_pct(float(h["Close"].iloc[-1]))
    assert res["p_win"] == res["wins"] / res["trials"]
    assert res["p_win"] < 0.60  # probabilité réelle, plus un affichage forcé à 60,0 %


def test_chute_probability_varies_with_the_stop_for_the_same_fixed_target():
    h = frame(walk(seed=11, drift=0.0, vol=0.02))
    tight = bp.chute_probability(h, stop_pct=5.0)
    wide = bp.chute_probability(h, stop_pct=25.0)
    assert tight["target_pct"] == wide["target_pct"]
    assert tight["p_win"] < wide["p_win"]
    assert tight["p_win"] != wide["p_win"]


def test_chute_probability_does_not_extend_the_past_trend():
    rng = np.random.default_rng(5)
    noise = rng.normal(0.0, 0.015, 400)
    up = frame(10 * np.exp(np.cumsum(noise + 0.003)))
    down = frame(10 * np.exp(np.cumsum(noise - 0.003)))
    r_up = bp.chute_probability(up, stop_pct=12.0)
    r_down = bp.chute_probability(down, stop_pct=12.0)
    assert abs(r_up["target_pct"] - r_down["target_pct"]) < 1e-6
    assert abs(r_up["p_win"] - r_down["p_win"]) < 1e-9


def test_chute_probability_horizons_one_month_six_months_one_year():
    h = frame(walk(seed=11, drift=0.0, vol=0.02))
    res = bp.chute_probability_horizons(h, stop_pct=12.0)
    assert set(res) == {21, 126, 252}
    assert [bp.CHUTE_HORIZONS[i][0] for i in range(3)] == ["1 mois", "6 mois", "1 an"]
    one_year = bp.chute_probability(h, stop_pct=12.0)
    assert res[252]["p_win"] == one_year["p_win"]
    assert res[21]["target_pct"] == res[252]["target_pct"] == one_year["target_pct"]
    assert res[21]["p_win"] <= res[126]["p_win"] <= res[252]["p_win"]
    for item in res.values():
        assert item["p_win"] == item["wins"] / item["trials"]
    assert bp.chute_probability_horizons(frame([10.0] * 10), stop_pct=12.0) is None


def test_chute_probability_below_sixty_percent_when_stop_is_too_close():
    h = frame(walk(seed=11, drift=0.0, vol=0.02))
    res = bp.chute_probability(h, stop_pct=0.8)
    assert res is not None
    assert res["target_pct"] == bp.drop_net_target_pct(float(h["Close"].iloc[-1]))
    assert res["p_win"] < 0.60


def test_drop_alert_message_contains_dates_and_figures():
    h = history_with_tail(PARIS_CLOSES, PARIS_DATES)
    drop = bp.detect_drop(h, min_pct=20.0)
    alert = dict(drop, ticker="STLAP.PA", name="Stellantis N.V.", isin="NL00150001Q9",
                 price=3.32, atr_pct=3.0, rsi=28.0, target_pct=14.2, stop_pct=6.0,
                 exit_price=3.79, max_entry=3.35, net_gain=25.0, net_pct=10.0,
                 p_win=0.634, p_low=0.621,
                 p_win_horizons={21: {"p_win": 0.201, "horizon": 21},
                                 126: {"p_win": 0.487, "horizon": 126},
                                 252: {"p_win": 0.634, "horizon": 252}},
                 summary="Stellantis est un constructeur automobile.", weak_history=False,
                 country="Netherlands", sector="Consumer Cyclical", industry="Auto Manufacturers",
                 city="Amsterdam", website="https://www.stellantis.com",
                 history_sessions=260, last_date="2026-11-17")
    text = bp.format_drop_alerts([alert])
    assert "Chute : Stellantis N.V." in text
    assert "2026-10-28" in text and "2026-11-17" in text
    assert "-22.5%" in text
    assert "Plus haut de la fenêtre : 4.28" in text
    assert "Gain après taxe/impôt : 25.00 € (10.0%)" in text
    assert "Chance d'atteindre la cible (indicatif) : 1 mois : 20.1% | 6 mois : 48.7% | 1 an : 63.4%" in text
    assert "RSI : 28" in text
    assert ("Présentation : Stellantis N.V. est une société néerlandaise du secteur de la consommation cyclique "
            "(constructeurs automobiles). Siège : Amsterdam. Site : stellantis.com.") in text
    assert "Description" not in text
    # Analyse en français : baisse mesurée, puis arguments et risques (données absentes ici).
    assert "Pourquoi la baisse : le cours a perdu 22.5%" in text
    assert "RSI à 28, en zone de survente" in text
    assert "Pourquoi ça pourrait remonter : RSI bas (28) : le titre est très vendu, un rebond technique est possible." in text
    assert "données financières incomplètes" in text
    assert "Risques :" in text and "Un avis n'est pas une garantie de gain." in text
    assert text.index("Présentation :") < text.index("Pourquoi la baisse :") < text.index("Risques :")
    without_isin = dict(alert, isin="")
    assert "Information manquante : ISIN" in bp.format_drop_alerts([without_isin])
    # Ancien format conservé si les probabilités par durée ne sont pas fournies.
    legacy = {k: v for k, v in alert.items() if k != "p_win_horizons"}
    assert "Chance d'atteindre la cible sur 1 an (252 séances, indicatif) : 63.4%" in bp.format_drop_alerts([legacy])


def test_company_analysis_explains_drop_upside_and_risks_without_promising():
    # Cas réel GDS.PA (Ramsay) : marge nette négative et dette élevée, mais trésorerie
    # positive, marge opérationnelle positive et objectif d'analystes au-dessus du cours.
    alert = {
        "ticker": "GDS.PA", "name": "Ramsay Générale de Santé SA", "price": 2.87,
        "change_pct": -65.25, "window_sessions": 17, "start_price": 8.25, "end_price": 2.87,
        "rsi": 29.0, "trend": False, "weak_history": False,
        "news_score": 0.0, "news_articles": 0,
        "fundamentals": {
            "profitMargins": -0.00898, "operatingMargins": 0.03694, "returnOnEquity": -0.02267,
            "debtToEquity": 348.78, "freeCashflow": 259350000, "revenueGrowth": 0.021,
            "currentRatio": 0.78, "targetMeanPrice": 7.3, "numberOfAnalystOpinions": 2,
            "recommendationKey": "strong_buy",
        },
    }
    text = bp.company_analysis(alert)
    assert "Pourquoi la baisse : le cours a perdu 65.2% en 17 séances (de 8.25 € à 2.87 €)" in text
    assert "aucune actualité récente disponible" in text
    assert "Pourquoi ça pourrait remonter : trésorerie disponible positive (259.4 M€)" in text
    assert "marge opérationnelle positive (3.7%)" in text
    assert "chiffre d'affaires en hausse (2.1%)" in text
    assert "objectif moyen des analystes à 7.30 € (2 avis), soit +154.4% par rapport au cours" in text
    assert "avis moyen des analystes : achat fort (2 analyste(s))" in text
    assert "Risques : marge nette négative (-0.9%)" in text
    assert "rentabilité des capitaux négative (-2.3%)" in text
    assert "endettement élevé (dette / capitaux propres 349%)" in text
    assert "liquidité comptable tendue (ratio courant 0.78)" in text
    assert "cours sous sa moyenne mobile 200 jours (tendance de fond baissière)" in text
    assert "la baisse peut continuer : le stop limite la perte, il ne l'empêche pas" in text
    assert "Un avis n'est pas une garantie de gain." in text
    assert "va remonter" not in text and "certain" not in text
    # Historique faible : pas de moyenne mobile 200 jours, donc pas de risque de tendance lié à la MM200.
    weak = dict(alert, weak_history=True)
    assert "moyenne mobile 200 jours" not in bp.company_analysis(weak)
    # Sans données financières : l'analyse le dit au lieu d'inventer des arguments.
    empty = bp.company_analysis({"price": 10.0, "change_pct": -50.0, "window_sessions": 10, "rsi": 50.0})
    assert "données financières indisponibles hors ligne" in empty
    assert "données financières incomplètes" in empty


def test_run_scan_alerts_drops_and_registers_followup():
    source = (ROOT / "agents_bourse.py").read_text(encoding="utf-8")
    assert "drop = detect_drop(h)" in source
    assert "drop_boot = chute_probability(h, drop_stop_pct" in source
    assert "drop_horizons = chute_probability_horizons(h, drop_stop_pct" in source
    assert '"p_win_horizons": drop_horizons' in source
    assert "drop_net_target_pct" in source
    assert 'count("drop_below_probability")' in source
    assert 'count("drop_below_net_gain")' in source
    assert 'drop_alerts.sort(key=lambda c: (c["p_win"], c.get("net_gain") or 0.0), reverse=True)' in source
    assert "top_drops = drop_alerts[:1]" in source
    assert 'd["country"] = drop_info.get("country") or ""' in source
    assert 'd["sector"] = drop_info.get("sector") or ""' in source
    assert 'd["industry"] = drop_info.get("industry") or ""' in source
    assert 'd["fundamentals"] = drop_info if isinstance(drop_info, dict) else {}' in source
    assert '"trend": bool(ind.get("trend", False))' in source
    assert 'lines.append(f"Présentation : {company_presentation(a)}")' in source
    assert 'analysis = company_analysis(a)' in source
    assert 'send_telegram(drop_text, subject=None)' in source
    assert '"strategie": "chute"' in source
    assert '"horizon": CFG.drop_horizon_sessions' in source
    assert '"chutes": {' in source
    assert 'write_telemetry(attempted_total, histories_total, len(scored), alert_count, top_alerts' in source


def test_drop_alert_excludes_leveraged_products_and_non_companies():
    # Règle 2026-12-30 (cas réel 3NVD.AS) : seules les entreprises sont alertées.
    # Yahoo classe les ETP en quoteType EQUITY : le nom sert aussi à les reconnaître.
    leverage = {"quoteType": "EQUITY", "typeDisp": "Equity",
                "longName": "Leverage Shares 3x NVIDIA ETP Securities",
                "shortName": "Leverage Shares 3x NVIDIA ETP S"}
    assert bp.is_company_security(leverage) is False
    for name in ("Xtrackers Physical Gold ETC",
                 "21shares Bitcoin ETP",
                 "Amundi MSCI World UCITS ETF",
                 "WisdomTree WTI Crude Oil 2x Daily Leveraged",
                 "Leverage Shares 5x Long Nasdaq 100 ETP Securities",
                 "VanEck Bitcoin ETN",
                 "BNP Paribas Call Warrant"):
        assert bp.is_company_security({"quoteType": "EQUITY", "longName": name}) is False
    # Sociétés réelles : autorisées.
    ramsay = {"quoteType": "EQUITY", "longName": "Ramsay Générale de Santé SA",
              "shortName": "RAMSAY GENERALE DE SANTE", "sector": "Healthcare",
              "industry": "Medical Care Facilities"}
    assert bp.is_company_security(ramsay) is True
    assert bp.is_company_security({"longName": "DMG MORI AKTIENGESELLSCHAFT",
                                   "shortName": "DMG MORI AG I", "sector": "Industrials",
                                   "industry": "Specialty Industrial Machinery"}) is True
    # Type de produit explicite : refusé même sans mot-clé dans le nom.
    assert bp.is_company_security({"quoteType": "ETF", "longName": "Produit X"}) is False
    # Fiche vide, absente ou sans identité d'entreprise : refusée (cas 21ON.DE,
    # ETP 21Shares dont la fiche Yahoo est vide).
    assert bp.is_company_security({}) is False
    assert bp.is_company_security(None) is False
    assert bp.is_company_security({"quoteType": "EQUITY", "typeDisp": "Equity"}) is False
    assert bp.is_company_security({"symbol": "21ON.DE", "isin": "CH1396389921"}) is False
    # Fiche réduite au nom : acceptée si le nom est celui d'une entreprise, refusée
    # si le nom est celui d'un produit.
    assert bp.is_company_security({"longName": "Swiss Re AG"}) is True
    assert bp.is_company_security({"longName": "Xtrackers Physical Gold ETC"}) is False
    source = (ROOT / "agents_bourse.py").read_text(encoding="utf-8")
    assert 'if not is_company_security(drop_company_info):' in source
    assert 'count("drop_non_company_filtered")' in source
    # Le filtre s'applique avant les seuils de chance et de gain net, qui ne changent pas.
    assert source.index("is_company_security(drop_company_info)") < source.index('count("drop_below_probability")')
    assert bp.CFG.drop_win_probability == 0.60
    assert bp.CFG.min_net_gain_pct == 10.0


def test_pepite_alert_excludes_leveraged_products_and_non_companies():
    # Règle 2026-12-30 étendue aux pépites : seules les entreprises sont alertées.
    source = (ROOT / "agents_bourse.py").read_text(encoding="utf-8")
    assert 'if not is_company_security(company_info):' in source
    assert 'count("non_company_filtered")' in source
    start = source.index("for c in scored:")
    end = source.index("top_alerts = alerts[:1]")
    block = source[start:end]
    assert "is_company_security(company_info)" in block
    # Après le dossier d'exclusion, avant le tri et l'envoi ; les seuils ne changent pas.
    assert block.index('count("spam_filtered")') < block.index("is_company_security(company_info)")
    assert '"non_company_filtered"' in source
    assert bp.CFG.min_net_gain_pct == 10.0
    assert bp.CFG.lower_bound_min == 0.40


def test_dashboard_displays_detected_drops():
    # Décision utilisateur 2027-01-01 : le site n'affiche que les titres envoyés sur Telegram
    # (alertes de suivi.json). Le bloc « Chutes détectées (dernier scan) » est supprimé.
    source = (ROOT / "index.html").read_text(encoding="utf-8")
    assert 'id="chutes"' not in source
    assert "Chutes détectées (dernier scan)" not in source
    assert "STATUT.audit.chutes" not in source
    assert "onclick=" not in source
