"""Tests du book : revalorisation des produits bookés, stockage Excel, PnL, routes.

Lancer : python -m unittest discover -s tests -v
Aucun appel à Yahoo : les cours sont simulés. Le book est écrit dans un
fichier Excel temporaire (variable BOOK_PATH).
"""
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from unittest import mock

DOSSIER = tempfile.mkdtemp()
os.environ["BOOK_PATH"] = os.path.join(DOSSIER, "book_test.xlsx")
os.environ["BOOK_AUTO"] = "0"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from openpyxl import load_workbook

import book_engine as be
import options_engine as oe
import strutu_engine as st
import valorisation_engine as ve
import main

MARCHE = {"S0": 100, "r": 3, "q": 2, "sigma": 25, "seed": 42, "n_simulations": 20000}
PRODUITS = {
    "option": dict(MARCHE, type="call", K=100, T=0.5, methode="bs"),
    "strategie": dict(MARCHE, strategie="bull_call_spread", K1=95, K2=110, T=0.5, methode="bs"),
    "phoenix": dict(MARCHE, nominal=1000, T=2, frequence=2, coupon=4, K_auto=100, B_phoenix=70,
                    B_pdi=60, memory=True, has_autocall=True),
    "autocall_plain": dict(MARCHE, nominal=1000, T=2, frequence=2, coupon=4, K_auto=100,
                           protection=True, B_pdi=60, has_autocall=True, first_call_months=6),
    "accumulateur": dict(MARCHE, T=0.5, frequence="hebdomadaire", strike_pct=90, ko_pct=105,
                         levier=2, quantite=10),
    "decumulateur": dict(MARCHE, T=0.5, frequence="hebdomadaire", strike_pct=110, ko_pct=95,
                         levier=2, quantite=10),
    "dra": dict(MARCHE, nominal=1000, T=1, borne_basse_pct=90, borne_haute_pct=110,
                coupon_annuel=8, frequence_paiement="trimestriel", methode="bs"),
}
D0 = datetime(2026, 12, 14, 10, 0, 0)


def vider_book():
    if os.path.exists(be.BOOK_PATH):
        os.remove(be.BOOK_PATH)


class TestRevalorisation(unittest.TestCase):
    def test_valeur_au_booking_egale_au_pricer(self):
        """À t = 0 et au spot du booking, on retrouve le prix des moteurs du pricer."""
        spec = ve.preparer_spec("option", PRODUITS["option"])
        self.assertAlmostEqual(ve.valeur_unitaire(spec, 100, .25, .03, .02, 0),
                               oe.bs_price("call", 100, 100, .5, .03, .02, .25), places=10)
        spec = ve.preparer_spec("phoenix", PRODUITS["phoenix"])
        ref = st.analyse_phoenix(100, .03, .02, .25, [.5, 1, 1.5, 2], 1, .7, .6, .04, 20000,
                                 memory=True, seed=42)["prix"] * 1000
        self.assertAlmostEqual(ve.valeur_unitaire(spec, 100, .25, .03, .02, 0), ref, places=8)

    def test_strike_fixe_quand_le_spot_bouge(self):
        """Le strike reste en niveau absolu : un call booké ATM prend de la valeur si le spot monte."""
        spec = ve.preparer_spec("option", PRODUITS["option"])
        self.assertAlmostEqual(ve.valeur_unitaire(spec, 110, .25, .03, .02, 0),
                               oe.bs_price("call", 110, 100, .5, .03, .02, .25), places=10)
        for produit in ("phoenix", "autocall_plain", "dra"):
            spec = ve.preparer_spec(produit, PRODUITS[produit])
            bas = ve.valeur_unitaire(spec, 70, .25, .03, .02, 0)
            haut = ve.valeur_unitaire(spec, 100, .25, .03, .02, 0)
            self.assertNotAlmostEqual(bas, haut, places=2, msg=produit)

    def test_temps_qui_passe(self):
        """Une option perd de la valeur temps ; à échéance elle vaut son intrinsèque."""
        spec = ve.preparer_spec("option", PRODUITS["option"])
        v0 = ve.valeur_unitaire(spec, 100, .25, .03, .02, 0)
        v1 = ve.valeur_unitaire(spec, 100, .25, .03, .02, .25)
        self.assertLess(v1, v0)
        self.assertEqual(ve.valeur_unitaire(spec, 112, .25, .03, .02, .6), 12.0)

    def test_athena_coupons_deja_accumules(self):
        """Après une date d'observation passée, le compteur de coupons de l'Athéna repart de 1, pas de 0."""
        res = st.analyse_autocall_plain(100, .03, .02, .25, [.5, 1.0], 1.0, .6, .04, 20000, seed=1,
                                        n_constats_passes=0)
        res_passe = st.analyse_autocall_plain(100, .03, .02, .25, [.5, 1.0], 1.0, .6, .04, 20000,
                                              seed=1, n_constats_passes=2)
        self.assertGreater(res_passe["prix"], res["prix"])

    def test_tous_les_produits_se_valorisent(self):
        for produit, p in PRODUITS.items():
            spec = ve.preparer_spec(produit, p)
            for t in (0.0, 0.1, 0.4):
                v = ve.valeur_unitaire(spec, 98, .27, .03, .02, t)
                self.assertTrue(v == v, msg=f"{produit} t={t}")   # pas de NaN

    def test_parametres_invalides(self):
        with self.assertRaises(ValueError):
            ve.preparer_spec("option", dict(PRODUITS["option"], type="digitale"))
        with self.assertRaises(ValueError):
            ve.preparer_spec("inconnu", {})


class TestBookExcel(unittest.TestCase):
    def setUp(self):
        vider_book()

    def test_booking_ecrit_dans_l_excel(self):
        for produit, p in PRODUITS.items():
            be.booker(produit, p, ticker="aapl", devise="USD", quantite=2, maintenant=D0)
        wb = load_workbook(be.BOOK_PATH)
        self.assertEqual(set(be.COLONNES) - set(wb.sheetnames), set())
        self.assertEqual(wb["Book"].max_row - 1, len(PRODUITS))
        self.assertEqual(wb["Book"]["F2"].value, "AAPL")

    def test_pnl_nul_au_booking_puis_suit_le_marche(self):
        t = be.booker("option", PRODUITS["option"], ticker="AAPL", quantite=10, maintenant=D0)
        res = be.valoriser(D0, enregistrer=False)
        self.assertAlmostEqual(res["total"]["pnl"], 0.0, places=8)
        be.relever_cours(lambda tk: 105.0, maintenant=D0 + timedelta(minutes=15))
        res = be.valoriser(D0 + timedelta(minutes=15))
        tau = 0.5 - 15 / (60 * 24 * 365.25)
        attendu = 10 * (oe.bs_price("call", 105, 100, tau, .03, .02, .25) - t["prix_execution_unitaire"])
        self.assertAlmostEqual(res["total"]["pnl"], attendu, places=6)
        self.assertGreater(res["total"]["pnl"], 0)

    def test_vente_et_prix_execution(self):
        """Phoenix vendu au pair : le PnL day-one du vendeur est la marge (pair - valeur modèle)."""
        t = be.booker("phoenix", PRODUITS["phoenix"], ticker="SX5E", sens="vente", quantite=3,
                      prix_execution=1000, maintenant=D0)
        res = be.valoriser(D0, enregistrer=False)
        self.assertAlmostEqual(res["total"]["pnl"], 3 * (1000 - t["valeur_modele_unitaire"]), places=6)

    def test_pnl_depuis_dernier_refresh(self):
        be.booker("option", PRODUITS["option"], ticker="AAPL", maintenant=D0)
        be.relever_cours(lambda tk: 101.0, maintenant=D0 + timedelta(minutes=15))
        r1 = be.valoriser(D0 + timedelta(minutes=15))
        be.relever_cours(lambda tk: 103.0, maintenant=D0 + timedelta(minutes=30))
        r2 = be.valoriser(D0 + timedelta(minutes=30))
        self.assertAlmostEqual(r2["total"]["pnl_depuis_dernier_refresh"],
                               r2["total"]["pnl"] - r1["total"]["pnl"], places=8)

    def test_yahoo_indisponible_garde_le_dernier_cours(self):
        be.booker("option", PRODUITS["option"], ticker="AAPL", maintenant=D0)

        def panne(tk):
            raise ConnectionError("pas de réseau")
        etat = be.relever_cours(panne)
        self.assertIn("non mis à jour", etat["AAPL"])
        self.assertEqual(be.valoriser(D0, enregistrer=False)["positions"][0]["spot"], 100.0)

    def test_marque_de_vol(self):
        be.booker("option", PRODUITS["option"], ticker="AAPL", maintenant=D0)
        be.marquer_vol("AAPL", 30)
        res = be.valoriser(D0, enregistrer=False)
        self.assertAlmostEqual(res["positions"][0]["vol_pct"], 30.0)
        self.assertGreater(res["total"]["pnl"], 0)            # long call, vega positif
        be.marquer_vol("AAPL", "")
        self.assertAlmostEqual(be.valoriser(D0, enregistrer=False)["positions"][0]["vol_pct"], 25.0)

    def test_cloture_et_annulation(self):
        a = be.booker("option", PRODUITS["option"], ticker="AAPL", maintenant=D0)
        b = be.booker("option", PRODUITS["option"], ticker="AAPL", maintenant=D0)
        be.saisir_cours("AAPL", 104, maintenant=D0 + timedelta(minutes=1))
        pos = be.cloturer(a["id"], maintenant=D0 + timedelta(minutes=1))
        be.annuler(b["id"])
        res = be.valoriser(D0 + timedelta(minutes=1), enregistrer=False)
        self.assertEqual(res["total"]["n_trades"], 0)
        self.assertAlmostEqual(res["pnl_realise"], round(pos["pnl"], 4), places=4)

    def test_excel_ouvert(self):
        be.booker("option", PRODUITS["option"], ticker="AAPL", maintenant=D0)
        with mock.patch("openpyxl.workbook.workbook.Workbook.save", side_effect=PermissionError):
            with self.assertRaises(be.ErreurBook):
                be.booker("option", PRODUITS["option"], ticker="AAPL", maintenant=D0)


class TestRoutesBook(unittest.TestCase):
    def setUp(self):
        vider_book()
        self.client = main.app.test_client()

    def test_parcours_complet(self):
        rep = self.client.post("/api/book", json={"produit": "option", "parametres": PRODUITS["option"],
                                                  "ticker": "AAPL", "devise": "USD", "sens": "achat",
                                                  "quantite": 5})
        self.assertEqual(rep.status_code, 200, rep.get_json())
        trade = rep.get_json()["trade"]
        self.assertNotIn("spec_json", trade)
        with mock.patch.object(main, "get_spot", return_value=110.0), \
                mock.patch.object(main, "get_vol_historique", return_value=22.0):
            d = self.client.post("/api/book/refresh").get_json()
        self.assertEqual(d["etat_cours"], {"AAPL": "ok"})
        self.assertGreater(d["total"]["pnl"], 0)
        self.assertEqual(d["refresh_minutes"], main.REFRESH_MINUTES)
        d = self.client.get("/api/book").get_json()
        self.assertEqual(d["positions"][0]["spot"], 110.0)
        d = self.client.post("/api/book/marque_vol", json={"ticker": "AAPL", "vol_pct": 40}).get_json()
        self.assertAlmostEqual(d["positions"][0]["vol_pct"], 40.0)
        rep = self.client.post(f"/api/book/{trade['id']}/cloturer")
        self.assertEqual(rep.status_code, 200)

    def test_erreurs_de_saisie(self):
        rep = self.client.post("/api/book", json={"produit": "option", "parametres": PRODUITS["option"],
                                                  "quantite": -1})
        self.assertEqual(rep.status_code, 400)
        rep = self.client.post("/api/book", json={"produit": "option"})
        self.assertEqual(rep.status_code, 400)
        rep = self.client.post("/api/book/inconnu/cloturer")
        self.assertEqual(rep.status_code, 400)


if __name__ == "__main__":
    unittest.main()
