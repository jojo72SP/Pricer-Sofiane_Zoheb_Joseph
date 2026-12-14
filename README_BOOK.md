# Book de trading et PnL (étape 1 sur 3)

[Retour au guide général](README.md)

L'onglet **IV. Book & PnL** transforme le pricer en petit outil de desk : on booke ce qu'on vient de pricer, les cours sont relevés toutes les 15 minutes, et le PnL du portefeuille se met à jour.

Feuille de route (échéance 31 janvier) :

1. **Book Excel + cours toutes les 15 min + PnL** : fait (ce guide).
2. Grecs du portefeuille (primaires et secondaires), PnL expliqué par grec, hedge delta / gamma / vega.
3. VaR et Expected Shortfall (historique en full reval, paramétrique delta-gamma) et stress tests.

## Utilisation

1. Dans un onglet I à III, pricer un produit (avec un ticker Yahoo dans le bloc t₀ si possible).
2. Sous le résultat, le bloc **Booker ce produit** propose : sens (achat / vente), quantité, prix d'exécution unitaire. Vide = prix du modèle, donc PnL nul au départ. Pour un Phoenix vendu au pair à 1 000, saisir 1000 : l'écart avec le modèle apparaît en PnL dès le booking.
3. Onglet **Book & PnL** : valeur du book, PnL latent, PnL depuis le dernier refresh, PnL réalisé, tableau par sous-jacent et par trade.
4. Bouton **Refresh** : relève les cours Yahoo tout de suite, revalorise et enregistre. Sinon, le serveur le fait seul toutes les 15 minutes tant qu'il tourne (`BOOK_REFRESH_MIN` pour changer la fréquence, `BOOK_AUTO=0` pour le couper).
5. Par sous-jacent : **vol de marque** (la vol utilisée pour revaloriser tous ses trades ; vide = vol de chaque booking) et **spot manuel** (marché fermé, sous-jacent sans ticker Yahoo).
6. Par trade : **Clôturer** (débouclage au prix du modèle, le PnL devient réalisé) ou **Annuler** (erreur de saisie, aucun PnL). Les deux demandent un second clic de confirmation.

Sans ticker, le trade est rattaché au sous-jacent `MANUEL`. Tous les trades sans ticker partagent alors le même spot : pour deux sous-jacents manuels différents, taper un nom dans le champ ticker (ex. `SX5E_MANUEL`). Yahoo échouera, et le cours restera celui du booking ou celui saisi à la main.

## Le fichier Excel

`book.xlsx`, à côté de `main.py` (variable `BOOK_PATH` pour le mettre ailleurs). Il est créé au premier booking et ignoré par git : chacun garde son propre book.

| Feuille | Contenu |
|---|---|
| `Book` | un trade par ligne : id, date, statut (vivant / clôturé / annulé), produit, libellé, ticker, sens, quantité, spot / vol / r / q du booking, échéance, valeur modèle et prix d'exécution unitaires, clôture, paramètres complets en JSON |
| `Marche` | chaque cours relevé : horodatage, ticker, spot, vol historique 1 an, source (yahoo, manuel, booking) |
| `Marques_Vol` | vol de marque par sous-jacent |
| `Valorisations` | à chaque refresh, la valeur et le PnL de chaque trade : c'est l'historique qui servira au PnL expliqué et à la VaR |

Si le fichier est ouvert dans Excel sous Windows, l'écriture est bloquée : le site affiche « ferme-le puis réessaie ». Sur Mac, Excel ne verrouille pas le fichier, mais il faut le fermer puis le rouvrir pour voir les nouvelles lignes.

## Comment un trade est revalorisé

`valorisation_engine.py`, fonction `valeur_unitaire(spec, S, sigma, r, q, t)` : c'est la seule porte d'entrée, réutilisée par les étapes 2 et 3.

- **Niveaux absolus.** Au booking, strike et barrières sont convertis en prix (ex. barrière 60 % d'un spot à 150 → 90). Quand le spot passe à 160, la barrière reste à 90 ; on la réexprime en % du nouveau spot avant d'appeler les moteurs. C'est la même astuce que `greeks_engine.py`.
- **Temps écoulé.** `t` = années depuis le booking (ACT/365,25). La maturité restante diminue, les dates d'observation passées sont retirées. Pour l'Athéna, le compteur de coupons accumulés tient compte des dates passées (paramètre `n_constats_passes` ajouté à `strutu_engine.py`, 0 par défaut : rien ne change pour le pricer).
- **Même graine.** Chaque trade garde sa graine Monte Carlo : le PnL bouge avec le marché, pas avec le bruit de simulation. Les produits Monte Carlo sont revalorisés avec 20 000 simulations au plus.
- **Valeur d'une position** = sens × quantité × valeur unitaire. Unité : 1 option, 1 stratégie, 1 note de nominal N (Phoenix, Athéna, DRA), 1 contrat (accumulateur).
- **PnL** = valeur actuelle − sens × quantité × prix d'exécution.

### Limite à connaître

Le produit est valorisé **encore en vie**. Un rappel déjà déclenché, un KO touché, des coupons déjà versés ou des actions déjà livrées par un accumulateur ne sont pas reconstitués à partir de l'historique. Quand un événement arrive, clôturer le trade. Un effet mémoire du Phoenix sur des coupons manqués dans le passé est aussi perdu. Une option arrivée à échéance vaut sa valeur intrinsèque ; un produit structuré échu vaut 0.

Les devises ne sont pas converties : si le book mélange USD et EUR, le total est signalé « devises mélangées ».

## Routes

| Route | Rôle |
|---|---|
| `POST /api/book` | booke `{produit, parametres, ticker, devise, sens, quantite, prix_execution}` ; `parametres` = exactement le JSON envoyé à la route de pricing |
| `GET /api/book` | positions valorisées avec les derniers cours connus, sans appel Yahoo ni écriture |
| `POST /api/book/refresh` | cours Yahoo + revalorisation + écriture dans `Valorisations` |
| `POST /api/book/<id>/cloturer` | débouclage au prix du modèle |
| `POST /api/book/<id>/annuler` | retire un trade saisi par erreur |
| `POST /api/book/marque_vol` | `{ticker, vol_pct}` ; `vol_pct` vide retire la marque |
| `POST /api/book/cours` | `{ticker, spot}` : cours manuel |

## Fichiers

- `valorisation_engine.py` : formulaire → spec (niveaux absolus), revalorisation de chaque produit, libellés.
- `book_engine.py` : lecture / écriture Excel (verrou entre le refresh automatique et les requêtes), cours, marques de vol, valorisation et PnL, clôture.
- `main.py` : routes ci-dessus et boucle de refresh (thread en arrière-plan).
- `tests/test_book.py` : 16 tests, sans Yahoo (cours simulés) : valeur au booking = prix du pricer, strike fixe quand le spot bouge, temps qui passe, Athéna en cours de vie, PnL d'un call contre Black-Scholes, Phoenix vendu au pair, PnL depuis le dernier refresh, panne Yahoo, marque de vol, clôture et annulation, Excel verrouillé, parcours complet des routes.
