"""Revalorisation d'un produit booké avec le marché du moment.

Ce module sert au book (PnL), puis aux grecs du portefeuille et à la VaR :
tout passe par une seule fonction, valeur_unitaire(spec, S, sigma, r, q, t).

Principe
--------
Au booking, on transforme le formulaire du pricer (en %, relatif au spot du
jour) en « spec » : niveaux ABSOLUS (strike, barrières en prix), dates en
années depuis le booking, unités décimales. Ensuite, pour revaloriser :
  - le spot S est celui du marché, les niveaux absolus ne bougent pas ;
    on les réexprime en % du nouveau spot avant d'appeler les moteurs ;
  - t est le temps écoulé depuis le booking (en années) : les dates
    d'observation passées sont retirées, la maturité restante diminue ;
  - la graine Monte Carlo du trade est toujours la même (nombres aléatoires
    communs) : le PnL bouge avec le marché, pas avec le bruit de simulation.

Hypothèse simplificatrice (à connaître) : on valorise le produit « encore en
vie ». Les événements passés (rappel déjà déclenché, coupons déjà versés,
KO déjà touché, actions déjà livrées) ne sont pas reconstitués à partir de
l'historique : il faut clôturer le trade dans le book quand ça arrive.
"""
import math

import numpy as np

import fixings_engine as fe
import options_engine as oe
import strategies_engine as se_strat
import strutu_engine as se

PRODUITS = {
    "option": "Option vanille",
    "strategie": "Stratégie d'options",
    "phoenix": "Phoenix",
    "autocall_plain": "Athéna (Autocall Plain)",
    "accumulateur": "Accumulateur",
    "decumulateur": "Décumulateur",
    "dra": "DRA Daily",
}

N_SIM_BOOK = 20000          # simulations par défaut pour revaloriser un produit Monte Carlo
EPS_T = 1e-6                # en dessous, le produit est considéré échu


# =====================================================================
# Lecture du formulaire du pricer (mêmes conventions que main.py)
# =====================================================================

def _f(p, cle, defaut=None):
    v = p.get(cle, defaut)
    if v is None or v == "" or isinstance(v, bool):
        if defaut is None:
            raise ValueError(f"Paramètre manquant ou invalide : {cle}.")
        v = defaut
    v = float(v)
    if not math.isfinite(v):
        raise ValueError(f"Le paramètre {cle} doit être un nombre fini.")
    return v


def _b(v):
    if isinstance(v, str):
        return v.strip().lower() in ("true", "1", "oui", "yes")
    return bool(v)


def _dates(T, frequence):
    n = T * frequence
    if T <= 0 or abs(n - round(n)) > 1e-9:
        raise ValueError("La maturité doit être un multiple de la période d'observation.")
    return [k / frequence for k in range(1, int(round(n)) + 1)]


def preparer_spec(produit, p):
    """Formulaire du pricer -> spec du trade (niveaux absolus, décimal).

    p contient les champs envoyés par l'interface (r, q, sigma, barrières en %).
    """
    if produit not in PRODUITS:
        raise ValueError(f"Produit inconnu : {produit}.")
    S0 = _f(p, "S0")
    if S0 <= 0:
        raise ValueError("Le spot doit être strictement positif.")
    spec = {
        "produit": produit, "S0": S0,
        "r": _f(p, "r") / 100, "q": _f(p, "q", 0) / 100, "sigma": _f(p, "sigma") / 100,
        "seed": int(_f(p, "seed", 42)),
        "n_simulations": int(min(_f(p, "n_simulations", N_SIM_BOOK), N_SIM_BOOK)),
        "methode": p.get("methode", "bs") if p.get("methode") in ("bs", "mc") else "bs",
    }
    if spec["sigma"] <= 0:
        raise ValueError("La volatilité doit être strictement positive.")

    if produit == "option":
        kind = p.get("type")
        if kind not in ("call", "put"):
            raise ValueError("Le type d'option doit être 'call' ou 'put'.")
        spec.update(type=kind, K=_f(p, "K"), T=_f(p, "T"))

    elif produit == "strategie":
        nom = p.get("strategie")
        if nom not in se_strat.STRATEGIES:
            raise ValueError("Stratégie inconnue.")
        defauts = se_strat.strikes_par_defaut(nom, S0)
        params = {"T": _f(p, "T"), "sens": p.get("sens", "haussier")}
        for cle in se_strat.STRATEGIES[nom]["parametres"]:
            params[cle] = _f(p, cle, defauts[cle])
        spec.update(strategie=nom, params=params, T=params["T"])

    elif produit == "phoenix":
        T = _f(p, "T")
        dates = _dates(T, int(_f(p, "frequence", 1)))
        coupon = p["coupon"]
        coupons = ([float(c) / 100 for c in coupon] if isinstance(coupon, list)
                   else [float(coupon) / 100] * len(dates))
        if len(coupons) != len(dates):
            raise ValueError("Le step-up doit avoir un coupon par date d'observation.")
        strike_pct = _f(p, "strike_pct", 100) / 100
        bonus = p.get("bonus_threshold")
        spec.update(T=T, dates=dates, coupons=coupons, nominal=_f(p, "nominal", 1000),
                    K_auto=_f(p, "K_auto", 100) / 100, B_phoenix=_f(p, "B_phoenix") / 100,
                    B_pdi=_f(p, "B_pdi") / 100, strike=strike_pct * S0,
                    memory=_b(p.get("memory", False)), has_autocall=_b(p.get("has_autocall", True)),
                    bonus_threshold=None if bonus in (None, "") else float(bonus) / 100,
                    bonus_amount=_f(p, "bonus_amount", 0) / 100, methode="mc")

    elif produit == "autocall_plain":
        T = _f(p, "T")
        dates = _dates(T, int(_f(p, "frequence", 2)))
        protection = _b(p.get("protection", True))
        has_autocall = _b(p.get("has_autocall", True))
        spec.update(T=T, dates=dates, nominal=_f(p, "nominal", 1000),
                    K_auto=_f(p, "K_auto", 100) / 100, coupon=_f(p, "coupon") / 100,
                    B_pdi=_f(p, "B_pdi", 60) / 100 if protection else None,
                    has_autocall=has_autocall, strike=S0,
                    first_call=_f(p, "first_call_months", 0) / 12 if has_autocall else None,
                    methode="mc")

    elif produit in ("accumulateur", "decumulateur"):
        T = _f(p, "T")
        frequence = p.get("frequence", "quotidien")
        if frequence not in fe.FREQUENCES_CONSTAT:
            raise ValueError("Fréquence de constat inconnue.")
        accu = produit == "accumulateur"
        n_fix = max(1, int(round(T * fe.FREQUENCES_CONSTAT[frequence])))
        spec.update(T=T, frequence=frequence, n_fix=n_fix,
                    K=_f(p, "strike_pct", 90 if accu else 110) / 100 * S0,
                    H=_f(p, "ko_pct", 105 if accu else 95) / 100 * S0,
                    levier=_f(p, "levier", 2), quantite=_f(p, "quantite", 1),
                    n_garanti=int(_f(p, "n_garanti", 0)),
                    livraison_au_ko=_b(p.get("livraison_au_ko", False)), methode="mc")

    elif produit == "dra":
        frequence = p.get("frequence_paiement", "trimestriel")
        if frequence not in fe.FREQUENCES_PAIEMENT:
            raise ValueError("Fréquence de paiement inconnue.")
        spec.update(T=_f(p, "T"), nominal=_f(p, "nominal", 1000),
                    L=_f(p, "borne_basse_pct", 90) / 100 * S0,
                    U=_f(p, "borne_haute_pct", 110) / 100 * S0,
                    coupon=_f(p, "coupon_annuel", 8) / 100, frequence_paiement=frequence)

    if not 0 < spec["T"] <= 30:
        raise ValueError("La maturité doit être comprise entre 0 et 30 ans.")
    # Contrôle : le produit doit se valoriser au moment du booking.
    valeur_unitaire(spec, S0, spec["sigma"], spec["r"], spec["q"], 0.0)
    return spec


# =====================================================================
# Revalorisation
# =====================================================================

def maturite_restante(spec, t):
    return spec["T"] - t


def est_echu(spec, t):
    return maturite_restante(spec, t) <= EPS_T


def _intrinseque_option(kind, S, K):
    return max(S - K, 0.0) if kind == "call" else max(K - S, 0.0)


def valeur_unitaire(spec, S, sigma, r, q, t, n_simulations=None):
    """Valeur d'UNE unité du produit, en position acheteuse, en devise du sous-jacent.

    S, sigma, r, q : marché du moment (décimal) ; t : temps écoulé depuis le
    booking, en années. Unité = 1 option, 1 stratégie, 1 note de nominal
    `nominal` (Phoenix, Athéna, DRA) ou 1 contrat (accumulateur).
    """
    if not (S > 0 and math.isfinite(S)):
        raise ValueError("Spot invalide pour la revalorisation.")
    sigma = max(float(sigma), 1e-4)
    produit = spec["produit"]
    n = int(n_simulations or spec["n_simulations"])
    seed = spec["seed"]
    tau = maturite_restante(spec, t)

    if produit == "option":
        if tau <= EPS_T:
            return _intrinseque_option(spec["type"], S, spec["K"])
        if spec["methode"] == "bs":
            return oe.bs_price(spec["type"], S, spec["K"], tau, r, q, sigma)
        Z = oe.tirages_normaux(n, seed)
        return oe.mc_prix(spec["type"], S, spec["K"], tau, r, q, sigma, Z)[0]

    if produit == "strategie":
        p = spec["params"]
        if tau <= EPS_T:
            total = 0.0
            for j in se_strat.construire_jambes(spec["strategie"], p):
                total += j["signe"] * (S if j["instrument"] == "action"
                                       else _intrinseque_option(j["instrument"], S, j["K"]))
            return total
        params = dict(p, T=tau)
        return se_strat.analyser_strategie(spec["strategie"], S, params, r, q, sigma,
                                           spec["methode"], n, seed)["cout_net"]

    if produit == "phoenix":
        dates = np.asarray(spec["dates"]) - t
        vivantes = dates > EPS_T
        if not vivantes.any():
            return 0.0
        coupons = list(np.asarray(spec["coupons"])[vivantes])
        res = se.analyse_phoenix(S, r, q, sigma, list(dates[vivantes]), spec["K_auto"],
                                 spec["B_phoenix"], spec["B_pdi"], coupons, n,
                                 memory=spec["memory"], has_autocall=spec["has_autocall"],
                                 bonus_threshold=spec["bonus_threshold"],
                                 bonus_amount=spec["bonus_amount"],
                                 strike_pct=spec["strike"] / S, seed=seed)
        return res["prix"] * spec["nominal"]

    if produit == "autocall_plain":
        dates = np.asarray(spec["dates"]) - t
        vivantes = dates > EPS_T
        if not vivantes.any():
            return 0.0
        passes = int((~vivantes).sum())
        premier = spec["first_call"]
        if premier is not None:
            premier = max(0.0, premier - t)
        res = se.analyse_autocall_plain(S, r, q, sigma, list(dates[vivantes]), spec["K_auto"],
                                        spec["B_pdi"], spec["coupon"], n, first_call_date=premier,
                                        seed=seed, has_autocall=spec["has_autocall"],
                                        strike_pct=spec["strike"] / S, n_constats_passes=passes)
        return res["prix"] * spec["nominal"]

    if produit in ("accumulateur", "decumulateur"):
        freq = fe.FREQUENCES_CONSTAT[spec["frequence"]]
        passes = int(math.floor(t * freq + 1e-9))
        restants = spec["n_fix"] - passes
        if restants <= 0:
            return 0.0
        d = fe.SENS[produit]
        garantis = max(0, spec["n_garanti"] - passes)
        res = fe._simuler_accumulateur(d, S, r, q, sigma, restants, freq, spec["K"] / S,
                                       spec["H"] / S, spec["levier"], spec["quantite"],
                                       garantis, spec["livraison_au_ko"], n, seed)
        return float(np.mean(res["valeur"]))

    if produit == "dra":
        if tau <= EPS_T:
            return 0.0
        return spec["nominal"] * fe.valeur_dra(spec["methode"], S, r, q, sigma, tau,
                                               spec["L"] / S, spec["U"] / S, spec["coupon"],
                                               spec["frequence_paiement"], n, seed)

    raise ValueError(f"Produit inconnu : {produit}.")


def libelle(spec):
    """Description courte du trade pour le tableau du book."""
    p = spec["produit"]
    mois = round(spec["T"] * 12)
    if p == "option":
        return f"{spec['type'].capitalize()} K={spec['K']:g} {mois}m"
    if p == "strategie":
        info = se_strat.STRATEGIES[spec["strategie"]]["nom"]
        ks = " / ".join(f"{k}={spec['params'][k]:g}" for k in ("K", "K1", "K2") if k in spec["params"])
        return f"{info} {ks} {mois}m"
    if p == "phoenix":
        return (f"Phoenix {mois}m, rappel {spec['K_auto']:.0%}, coupon {spec['B_phoenix']:.0%}, "
                f"PDI {spec['B_pdi']:.0%}")
    if p == "autocall_plain":
        pdi = "sans PDI" if spec["B_pdi"] is None else f"PDI {spec['B_pdi']:.0%}"
        return f"Athéna {mois}m, coupon {spec['coupon']:.2%}/obs, {pdi}"
    if p in ("accumulateur", "decumulateur"):
        return (f"{PRODUITS[p]} {mois}m, K={spec['K']:.2f}, KO={spec['H']:.2f}, "
                f"x{spec['levier']:g}")
    if p == "dra":
        return f"DRA {mois}m [{spec['L']:.2f} ; {spec['U']:.2f}], {spec['coupon']:.2%}/an"
    return PRODUITS.get(p, p)
