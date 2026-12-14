"""Book de trading stocké dans un fichier Excel (book.xlsx).

Quatre feuilles, lisibles et modifiables à la main dans Excel :
  - Book           : un trade par ligne (paramètres, sens, quantité, prix d'exécution) ;
  - Marche         : les cours relevés (toutes les 15 min + chaque refresh) ;
  - Marques_Vol    : la volatilité de marque par sous-jacent (sinon vol du booking) ;
  - Valorisations  : l'historique des valeurs et PnL de chaque trade, à chaque refresh.

Conventions
-----------
- valeur d'une position = sens x quantité x valeur unitaire (sens = +1 achat, -1 vente) ;
- PnL = valeur actuelle - valeur d'entrée, valeur d'entrée = sens x quantité x prix d'exécution ;
- le prix d'exécution unitaire vaut par défaut la valeur du modèle au booking
  (PnL nul au départ). On peut saisir le prix réellement traité (ex : 1000 pour
  un Phoenix vendu au pair) : l'écart avec le modèle apparaît alors en PnL day-one.
- la vol de valorisation d'un sous-jacent est la marque de la feuille Marques_Vol
  si elle existe, sinon la vol saisie au booking du trade.
"""
import json
import math
import os
import threading
import uuid
from datetime import datetime

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill

import valorisation_engine as ve

BOOK_PATH = os.environ.get("BOOK_PATH",
                           os.path.join(os.path.dirname(os.path.abspath(__file__)), "book.xlsx"))
FORMAT_DATE = "%Y-%m-%d %H:%M:%S"
JOURS_AN = 365.25

COLONNES = {
    "Book": ["id", "date_booking", "statut", "produit", "libelle", "ticker", "devise", "sens",
             "quantite", "spot_booking", "vol_booking_pct", "r_pct", "q_pct", "maturite_ans",
             "date_echeance", "valeur_modele_unitaire", "prix_execution_unitaire",
             "date_cloture", "valeur_cloture", "pnl_realise", "spec_json", "parametres_json"],
    "Marche": ["horodatage", "ticker", "spot", "devise", "vol_hist_pct", "source"],
    "Marques_Vol": ["ticker", "vol_pct", "horodatage"],
    "Valorisations": ["horodatage", "id", "ticker", "spot", "vol_pct", "valeur_unitaire",
                      "valeur_position", "pnl"],
}

_verrou = threading.RLock()


class ErreurBook(Exception):
    """Erreur de lecture / écriture du fichier Excel (message pour l'utilisateur)."""


# =====================================================================
# Accès au fichier Excel
# =====================================================================

def _creer_classeur():
    wb = Workbook()
    wb.remove(wb.active)
    entete = Font(bold=True, color="FFFFFF")
    fond = PatternFill("solid", fgColor="14213D")
    for nom, colonnes in COLONNES.items():
        ws = wb.create_sheet(nom)
        ws.append(colonnes)
        for cellule in ws[1]:
            cellule.font, cellule.fill = entete, fond
        ws.freeze_panes = "A2"
        for i, col in enumerate(colonnes, start=1):
            ws.column_dimensions[ws.cell(1, i).column_letter].width = max(12, min(len(col) + 4, 28))
    return wb


def _ouvrir():
    if not os.path.exists(BOOK_PATH):
        wb = _creer_classeur()
        _sauver(wb)
        return wb
    try:
        wb = load_workbook(BOOK_PATH)
    except Exception as e:
        raise ErreurBook(f"Impossible de lire {os.path.basename(BOOK_PATH)} : {e}")
    for nom, colonnes in COLONNES.items():      # feuille supprimée à la main : on la recrée
        if nom not in wb.sheetnames:
            ws = wb.create_sheet(nom)
            ws.append(colonnes)
    return wb


def _sauver(wb):
    try:
        wb.save(BOOK_PATH)
    except PermissionError:
        raise ErreurBook(f"{os.path.basename(BOOK_PATH)} est ouvert dans Excel : ferme-le puis réessaie.")


def _lignes(wb, feuille):
    ws = wb[feuille]
    lignes = list(ws.iter_rows(values_only=True))
    if not lignes:
        return []
    entetes = [str(h) for h in lignes[0]]
    return [dict(zip(entetes, l)) for l in lignes[1:] if any(v is not None for v in l)]


def lire(feuille):
    with _verrou:
        return _lignes(_ouvrir(), feuille)


def _ajouter(wb, feuille, ligne):
    wb[feuille].append([ligne.get(c) for c in COLONNES[feuille]])


def _maintenant():
    return datetime.now().replace(microsecond=0)


def _date(v):
    if isinstance(v, datetime):
        return v
    return datetime.strptime(str(v), FORMAT_DATE)


def annees_ecoulees(debut, fin):
    return max(0.0, (fin - debut).total_seconds() / (86400 * JOURS_AN))


# =====================================================================
# Booking
# =====================================================================

def booker(produit, parametres, ticker="", devise="", sens="achat", quantite=1.0,
           prix_execution=None, maintenant=None):
    """Ajoute un trade au book. Renvoie la ligne enregistrée."""
    if sens not in ("achat", "vente"):
        raise ValueError("Le sens doit être 'achat' ou 'vente'.")
    quantite = float(quantite)
    if not (quantite > 0 and math.isfinite(quantite)):
        raise ValueError("La quantité doit être strictement positive.")
    spec = ve.preparer_spec(produit, parametres)
    modele = ve.valeur_unitaire(spec, spec["S0"], spec["sigma"], spec["r"], spec["q"], 0.0)
    if prix_execution in (None, ""):
        prix = modele
    else:
        prix = float(prix_execution)
        if not math.isfinite(prix):
            raise ValueError("Le prix d'exécution doit être un nombre.")
    date = maintenant or _maintenant()
    echeance = datetime.fromtimestamp(date.timestamp() + spec["T"] * 86400 * JOURS_AN)
    ticker = (ticker or "").strip().upper()
    ligne = {
        "id": uuid.uuid4().hex[:8], "date_booking": date.strftime(FORMAT_DATE), "statut": "vivant",
        "produit": produit, "libelle": ve.libelle(spec), "ticker": ticker or "MANUEL",
        "devise": devise or "", "sens": sens, "quantite": quantite,
        "spot_booking": spec["S0"], "vol_booking_pct": round(spec["sigma"] * 100, 6),
        "r_pct": round(spec["r"] * 100, 6), "q_pct": round(spec["q"] * 100, 6),
        "maturite_ans": spec["T"], "date_echeance": echeance.strftime("%Y-%m-%d"),
        "valeur_modele_unitaire": modele, "prix_execution_unitaire": prix,
        "spec_json": json.dumps(spec), "parametres_json": json.dumps(parametres),
    }
    with _verrou:
        wb = _ouvrir()
        _ajouter(wb, "Book", ligne)
        # Le spot du booking sert de premier cours connu pour ce sous-jacent.
        _ajouter(wb, "Marche", {"horodatage": ligne["date_booking"], "ticker": ligne["ticker"],
                                "spot": spec["S0"], "devise": devise, "source": "booking"})
        _sauver(wb)
    return ligne


def _modifier_trade(id_trade, champs):
    with _verrou:
        wb = _ouvrir()
        ws = wb["Book"]
        entetes = [c.value for c in ws[1]]
        for ligne in ws.iter_rows(min_row=2):
            if ligne[entetes.index("id")].value == id_trade:
                for cle, v in champs.items():
                    ligne[entetes.index(cle)].value = v
                _sauver(wb)
                return
    raise ValueError(f"Trade {id_trade} introuvable.")


def trades(statut="vivant", wb=None):
    tous = _lignes(wb, "Book") if wb is not None else lire("Book")
    return [t for t in tous if statut is None or t["statut"] == statut]


# =====================================================================
# Marché : cours, vol de marque
# =====================================================================

def derniers_cours(wb=None):
    """Dernier spot connu par ticker : {ticker: {spot, horodatage, source}}."""
    cours = {}
    for l in (_lignes(wb, "Marche") if wb is not None else lire("Marche")):
        if l["spot"] is None:
            continue
        cours[l["ticker"]] = {"spot": float(l["spot"]), "horodatage": str(l["horodatage"]),
                              "source": l["source"], "devise": l.get("devise")}
    return cours


def marques_vol(wb=None):
    lignes = _lignes(wb, "Marques_Vol") if wb is not None else lire("Marques_Vol")
    return {l["ticker"]: float(l["vol_pct"]) for l in lignes if l["vol_pct"] is not None}


def marquer_vol(ticker, vol_pct):
    """Fixe (ou retire si vol_pct est vide) la vol de marque d'un sous-jacent."""
    ticker = (ticker or "").strip().upper()
    if not ticker:
        raise ValueError("Ticker manquant.")
    if vol_pct not in (None, ""):
        vol_pct = float(vol_pct)
        if not 0 < vol_pct <= 200:
            raise ValueError("La vol de marque doit être comprise entre 0 et 200 %.")
    with _verrou:
        wb = _ouvrir()
        ws = wb["Marques_Vol"]
        for ligne in list(ws.iter_rows(min_row=2)):
            if ligne[0].value == ticker:
                ws.delete_rows(ligne[0].row)
        if vol_pct not in (None, ""):
            ws.append([ticker, vol_pct, _maintenant().strftime(FORMAT_DATE)])
        _sauver(wb)


def relever_cours(fetch_spot, fetch_vol=None, maintenant=None):
    """Relève le spot de chaque sous-jacent du book et l'écrit dans la feuille Marche.

    fetch_spot(ticker) -> float ; fetch_vol(ticker) -> vol historique en % (facultatif).
    Un échec (Yahoo indisponible, ticker manuel) laisse le dernier cours connu.
    Renvoie {ticker: "ok" | message d'erreur}.
    """
    date = (maintenant or _maintenant()).strftime(FORMAT_DATE)
    tickers = sorted({t["ticker"] for t in trades() if t["ticker"] and t["ticker"] != "MANUEL"})
    nouvelles, etat = [], {}
    for tk in tickers:
        try:
            spot = float(fetch_spot(tk))
            if not (spot > 0 and math.isfinite(spot)):
                raise ValueError("cours invalide")
            vol = None
            if fetch_vol is not None:
                try:
                    vol = round(float(fetch_vol(tk)), 4)
                except Exception:
                    vol = None
            nouvelles.append({"horodatage": date, "ticker": tk, "spot": spot,
                              "vol_hist_pct": vol, "source": "yahoo"})
            etat[tk] = "ok"
        except Exception as e:
            etat[tk] = f"cours non mis à jour ({e})"
    if nouvelles:
        with _verrou:
            wb = _ouvrir()
            for l in nouvelles:
                _ajouter(wb, "Marche", l)
            _sauver(wb)
    return etat


def saisir_cours(ticker, spot, maintenant=None):
    """Cours saisi à la main (ticker MANUEL ou marché fermé)."""
    spot = float(spot)
    if not (spot > 0 and math.isfinite(spot)):
        raise ValueError("Le spot doit être strictement positif.")
    with _verrou:
        wb = _ouvrir()
        _ajouter(wb, "Marche", {"horodatage": (maintenant or _maintenant()).strftime(FORMAT_DATE),
                                "ticker": (ticker or "").strip().upper(), "spot": spot,
                                "source": "manuel"})
        _sauver(wb)


# =====================================================================
# Valorisation du book et PnL
# =====================================================================

def marche_du_trade(t, cours, marques):
    """(spot, vol décimale, r, q) utilisés pour revaloriser ce trade."""
    spec = json.loads(t["spec_json"])
    spot = cours.get(t["ticker"], {}).get("spot", spec["S0"])
    vol = marques.get(t["ticker"])
    sigma = spec["sigma"] if vol is None else vol / 100
    return spec, spot, sigma, spec["r"], spec["q"]


def valoriser(maintenant=None, enregistrer=True):
    """Revalorise tous les trades vivants. Renvoie positions + totaux.

    enregistrer=True ajoute une ligne par trade dans la feuille Valorisations.
    """
    date = maintenant or _maintenant()
    with _verrou:
        wb = _ouvrir()
        cours, marques = derniers_cours(wb), marques_vol(wb)
        vivants, clotures = trades("vivant", wb), trades("clôturé", wb)
        precedents = {}
        for l in _lignes(wb, "Valorisations"):
            precedents[l["id"]] = l
    positions, a_ecrire = [], []
    for t in vivants:
        spec, S, sigma, r, q = marche_du_trade(t, cours, marques)
        signe = 1.0 if t["sens"] == "achat" else -1.0
        qte = float(t["quantite"])
        tps = annees_ecoulees(_date(t["date_booking"]), date)
        erreur = None
        try:
            unitaire = ve.valeur_unitaire(spec, S, sigma, r, q, tps)
        except Exception as e:
            unitaire, erreur = None, str(e)
        entree = signe * qte * float(t["prix_execution_unitaire"])
        valeur = None if unitaire is None else signe * qte * unitaire
        pnl = None if valeur is None else valeur - entree
        prec = precedents.get(t["id"])
        pnl_veille = None
        if pnl is not None and prec is not None and prec.get("pnl") is not None:
            pnl_veille = pnl - float(prec["pnl"])
        positions.append({
            "id": t["id"], "produit": t["produit"], "nom_produit": ve.PRODUITS.get(t["produit"]),
            "libelle": t["libelle"], "ticker": t["ticker"], "devise": t["devise"],
            "sens": t["sens"], "quantite": qte, "date_booking": str(t["date_booking"]),
            "date_echeance": str(t["date_echeance"]), "spot_booking": float(t["spot_booking"]),
            "spot": S, "vol_pct": sigma * 100, "maturite_restante_ans": max(0.0, spec["T"] - tps),
            "echu": ve.est_echu(spec, tps),
            "prix_execution_unitaire": float(t["prix_execution_unitaire"]),
            "valeur_unitaire": unitaire, "valeur_entree": entree, "valeur": valeur,
            "pnl": pnl, "pnl_depuis_dernier_refresh": pnl_veille, "erreur": erreur,
            "horodatage_cours": cours.get(t["ticker"], {}).get("horodatage"),
        })
        if valeur is not None:
            a_ecrire.append({"horodatage": date.strftime(FORMAT_DATE), "id": t["id"],
                             "ticker": t["ticker"], "spot": S, "vol_pct": round(sigma * 100, 6),
                             "valeur_unitaire": unitaire, "valeur_position": valeur,
                             "pnl": pnl})
    if enregistrer and a_ecrire:
        with _verrou:
            wb = _ouvrir()
            for l in a_ecrire:
                _ajouter(wb, "Valorisations", l)
            _sauver(wb)

    par_ticker = {}
    for p in positions:
        g = par_ticker.setdefault(p["ticker"], {"ticker": p["ticker"], "devise": p["devise"],
                                                "spot": p["spot"], "n_trades": 0, "valeur": 0.0,
                                                "pnl": 0.0})
        g["n_trades"] += 1
        g["valeur"] += p["valeur"] or 0.0
        g["pnl"] += p["pnl"] or 0.0
    ok = [p for p in positions if p["pnl"] is not None]
    devises = sorted({p["devise"] for p in positions if p["devise"]})
    return {
        "horodatage": date.strftime(FORMAT_DATE),
        "positions": positions,
        "par_sous_jacent": list(par_ticker.values()),
        "total": {"valeur": sum(p["valeur"] for p in ok), "pnl": sum(p["pnl"] for p in ok),
                  "pnl_depuis_dernier_refresh": sum(p["pnl_depuis_dernier_refresh"] or 0.0 for p in ok),
                  "n_trades": len(positions),
                  "multi_devises": len(devises) > 1, "devises": devises},
        "pnl_realise": sum(float(t["pnl_realise"] or 0.0) for t in clotures),
        "marques_vol": marques,
        "cours": cours,
        "fichier": os.path.basename(BOOK_PATH),
    }


def cloturer(id_trade, maintenant=None):
    """Débouclage au prix du modèle : le PnL devient réalisé et le trade sort du book vivant."""
    date = maintenant or _maintenant()
    res = valoriser(date, enregistrer=False)
    pos = next((p for p in res["positions"] if p["id"] == id_trade), None)
    if pos is None:
        raise ValueError(f"Trade vivant {id_trade} introuvable.")
    if pos["valeur"] is None:
        raise ValueError(f"Impossible de valoriser le trade : {pos['erreur']}")
    _modifier_trade(id_trade, {"statut": "clôturé", "date_cloture": date.strftime(FORMAT_DATE),
                               "valeur_cloture": round(pos["valeur"], 4),
                               "pnl_realise": round(pos["pnl"], 4)})
    return pos


def annuler(id_trade):
    """Erreur de saisie : le trade est retiré du book sans PnL (reste visible dans l'Excel)."""
    _modifier_trade(id_trade, {"statut": "annulé"})
