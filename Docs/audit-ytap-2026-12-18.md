# Audit Ytap — 18 décembre 2026

Audit complet mené avec les skills Matt Pocock (`code-review` en deux axes — Standards et Spec — puis un check complet en trois workers : Standards, Spec, Vérification), suivi des correctifs et de la publication de la **3.2.2** sur PyPI.

**État final** : Ytap **3.2.3** publié et vérifié installable (`pip install ytap==3.2.3`), support officiel **Python 3.11–3.15 sur Windows et Linux**, documentation en ligne sur https://star-lore.mintlify.app, 80 tests verts, CI verte sur `main` (lint + Ubuntu/Windows × Python 3.11–3.15 + Mintlify). Dépôt nettoyé : seule la branche `main` subsiste.

## Exigences de compatibilité (précisées par Mathieux le 18 déc. 2026)

- **Plateformes : Windows et Linux.** Ytap doit fonctionner sur les deux. Tout changement futur doit garder les deux plateformes vertes : la matrice CI (Ubuntu/Windows) l'impose, les chemins spécifiques (lecture clavier ctypes Windows, détection VLC Program Files, lecteur POSIX) sont maintenus des deux côtés, et la machine Windows de Mathieux reste l'arbitre du comportement Windows.
- **Versions Python : 3.11 à 3.15**, comme anime-sama-api (`requires-python >=3.11`, classifiers 3.11–3.15). **Réalisé le 18 déc. 2026 (3.2.3)** : tests vérifiés verts sur Python 3.14.11 et 3.15.3 (aucun warning de dépréciation), classifiers 3.14/3.15 ajoutés, matrice CI étendue à 3.11–3.15 sur Ubuntu et Windows (10/10 jobs verts), support publié sur PyPI.

---

## 1. Revue passe 1 — Ytap 3.2.0 (diff 3.1.0 → 3.2.0)

### Axe Standards — violations dures
- CONTRIBUTING « Releasing » décrivait une publication via secret `PYPI_TOKEN`, alors que `release.yml` utilise Trusted Publishing OIDC.
- CHANGELOG 3.2.0 : sémantique `loop` fausse (« passes loop to play_audio » alors que le code rejoue la playlist entière avec `loop=False` par piste).
- `print` d'erreur inatteignable dans `search_youtube` (placé après un `break` inconditionnel) : les échecs API retournaient `[]` en silence.
- CI dupliquée entre `tests.yml` et `release.yml` ; installation ruff redondante dans le job de test.

### Axe Standards — jugements
- `--player` transmis par mutation de `os.environ["YTAP_PLAYER"]` ; liste des lecteurs dupliquée (argparse vs utils).
- `_play_video` Middle Man ; construction des options dupliquée dans `_run_player`.
- Nouvelle surface CLI/retry sans tests.

### Axe Spec
- `--playlist` demandait encore une confirmation y/n : pas non-interactif, contrairement au README.
- `_read_text_line(timeout=...)` implémenté mais jamais appelé avec un timeout.
- CHANGELOG sur-attribuait à 3.2.0 des éléments antérieurs au point fixe de la revue (vérifié ensuite par `git tag --contains` : première livraison réelle en v3.2.0, attribution honnête).
- Suppression de `ytap-diagnostic.py` non documentée.
- Retry incohérent : `search_youtube` ne retentait plus les 4xx, `play_playlist` si.
- `--query` + `--playlist` combinés : `--query` gagnait en silence.
- Bonus trouvé pendant les correctifs : `NameError` latent dans `play_playlist` après 3 échecs API (variable `items` indéfinie).

## 2. Revue passe 2 — branche de correctifs

### Standards
- Aucune violation dure. Deux jugements mineurs : le dict de `_player_order` dupliquait `SUPPORTED_PLAYERS` (source unique à moitié tenue) ; un test vérifiait la valeur littérale du tuple au lieu de prouver la propriété « source unique ».

### Spec
- 9 exigences sur 10 tenues. Écart réel : avec fzf installé, un timeout au menu principal affichait « Invalid option » en boucle au lieu de la sortie propre promise.

## 3. Check complet — `main` après PR #8 et #9

### Standards (repo entier)
- 3 violations dures, toutes config/docs : `uv.lock` désynchronisé (3.2.0 vs 3.2.1) ; ruff non épinglé en CI alors que `pyproject.toml` l'épingle ; README « Development » contredisant CONTRIBUTING.
- Judgements : `utils.py` (1 474 lignes) mélange API, clavier, drivers mpv/VLC et UI (Divergent Change) ; messages dupliqués (« No YouTube API key… » ×3, « Failed to get an audio URL… » ×3, « Now Playing » ×2, classe `OVERLAPPED` ×2, blocs fzf ×2) ; version dupliquée (`pyproject.toml` + `__init__.py`) ; ruff déclaré deux fois ; prose README recopiée dans les `.mdx` ; paramètre `event_type` inutilisé ; `is_mpv_installed()`/`is_vlc_installed()` inutilisés en production ; couple `(loop, player)` voyageant partout ; résultats de recherche en tuples nus ; trois tables de touches fléchées ; choix de menu en chaînes `"1".."4"` ; `next(title …)` sans défaut ; `except Exception` larges ×3 ; mot de passe VLC en argument CLI ; `preview = true` du formateur ruff ; actions GitHub épinglées par tag majeur ; classifier Python 3.14 sans couverture CI ; `docs.json` minifié ; `install.sh` non référencé.
- Trous de tests : `_configure` non testé ; chemins ctypes Windows non couverts ; pas d'outil de couverture.

### Spec (promesses vs code)
- Playlists de plus de 50 titres tronquées en silence (pas de pagination).
- Timeout non applicable au repli `input()` (stdin non-tty) : limite du mécanisme, documentée.
- Non documentés : `--version` ; `--loop` au menu interactif ; codes de sortie toujours 0 sur échec géré ; plafond de 20 résultats de recherche ; détection automatique de VLC sous Windows ; `install.sh` ; flux après lecture asymétrique ; `--playlist` exige un ID nu ; Échap dans fzf quitte l'application.
- Contredits par le code : Ctrl+C dans le prompt de recherche fzf lançait la recherche au lieu de quitter ; « q — back to the menu » faux en mode `--query`/`--playlist` ; `YTAP_VLC_PATH` invalide désactivait VLC en silence ; Unreleased incomplet (Mintlify et réécriture CONTRIBUTING absents) ; classifier Python 3.14 sans tests.

### Vérification
- Installation propre OK, 73 tests verts, ruff propre, wheel/sdist sains (`twine check` PASSED), CI 8/8, doc en ligne. PyPI en retard d'une section Unreleased sur `main`.

## 4. Revue finale — diff de release 3.2.2
- Standards : aucune violation dure ; jugements mineurs (import `tempfile` local dans un test, codes fzf 130/0/1 en nombres magiques commentés, version dupliquée préexistante, prose doc dupliquée entre surfaces, nit de quoting).
- Spec : les 3 correctifs promis vérifiés dans le code ; aucun scope creep ; version 3.2.2 cohérente partout. Nuance : « playlists play in full » avec plafond de sécurité à 500 titres.

---

## TODO

### Revue passe 1 — correctifs (PR #8)
- [x] CONTRIBUTING réécrit : Trusted Publishing OIDC
- [x] CHANGELOG : sémantique `loop` corrigée, suppression de `ytap-diagnostic.py` documentée, section Unreleased ajoutée
- [x] `print` d'erreur ressuscité via helper `_api_get` partagé (+ `NameError` latent corrigé)
- [x] CI factorisée en workflow réutilisable (`workflow_call`), ruff redondant retiré — appliqué par Mathieux via `git am` (l'intégration GitHub refuse les fichiers workflow en 403)
- [x] `--player` en paramètre explicite de bout en bout, `SUPPORTED_PLAYERS` source unique, `YTAP_PLAYER` en repli
- [x] `_play_video` → `_announce_and_play` (responsabilité documentée)
- [x] `_select_from_results` : construction d'options factorisée
- [x] Tests de la nouvelle surface : 45 → 69 tests
- [x] `--playlist` non-interactif (`confirm=False` côté CLI)
- [x] Timeout branché sur tous les prompts (`PROMPT_TIMEOUT_SECONDS = 600`, sortie propre)
- [x] Retry aligné (réseau/5xx seulement, 3 tentatives, backoff 1 s/2 s)
- [x] `--query` / `--playlist` mutuellement exclusifs
- [x] PR #8 mergée sur `main`

### Revue passe 2 — derniers points
- [x] Timeout fzf : menu principal qui sort proprement (subprocess fzf gardés par le timeout)
- [x] Registre des lecteurs construit depuis `SUPPORTED_PLAYERS` (échec bruyant si divergence)
- [x] Test « source unique » remplacé par un test qui prouve la propriété (choices argparse == constante)
- [x] 73 tests verts, CI 14/14

### Mintlify
- [x] `docs.json` + pages Introduction / Usage / Changelog (PR #9)
- [x] PR #9 mergée, check Mintlify vert, site en ligne : https://star-lore.mintlify.app

### Check complet → correctifs 3.2.2
- [x] Ctrl+C dans le prompt de recherche fzf quitte l'application (TDD)
- [x] `YTAP_VLC_PATH` invalide retombe sur la recherche PATH / Program Files (TDD)
- [x] Pagination des playlists au-delà de 50 titres (plafond 500, échec de page ultérieure géré) (TDD)
- [x] 80 tests verts (73 + 7 nouveaux)
- [x] README « Development » aligné sur CONTRIBUTING
- [x] Documentation précisée : `--version`, codes de sortie, plafond de 20 résultats, ID de playlist nu, détection auto VLC Windows, `q`/Échap/Ctrl+C en mode direct, `--loop` au menu (README + Mintlify synchronisés)
- [x] CHANGELOG [3.2.2] complété (Mintlify, Trusted Publishing, correctifs, cohérence)
- [x] Version 3.2.2 dans `pyproject.toml` **et** `ytap/__init__.py`
- [x] `uv.lock` régénéré (3.2.2)
- [x] Classifier Python 3.14 retiré (matrice CI 3.11–3.13)
- [x] `docs.json` pretty-printé
- [x] Ruff épinglé en CI (`ruff>=0.17.7`) — patch appliqué par Mathieux via `git am`
- [x] Revue finale deux axes sur le diff de release : aucune violation dure, promesses vérifiées
- [x] PR #10 mergée
- [x] Tag `v3.2.2` + release GitHub publiée
- [x] Publication PyPI 3.2.2 vérifiée par installation réelle
- [x] Ancienne clé API Google supprimée, nouvelle clé créée (confirmé par Mathieux)

### Compatibilité Python 3.11–3.15 (demandé le 18 déc. 2026)
- [x] Vérification des tests sur Python 3.14.11 et 3.15.3 : verts, aucun warning de dépréciation
- [x] Classifiers 3.14 et 3.15 ajoutés dans `pyproject.toml`
- [x] Matrice CI étendue à 3.11–3.15 sur Ubuntu et Windows (patch appliqué par Mathieux ; 10/10 jobs verts)
- [x] Entrée CHANGELOG + PR #11 mergée
- [x] Tag `v3.2.3` + release GitHub publiée ; workflow Release vert
- [x] PyPI 3.2.3 vérifiée par installation réelle, classifiers 3.11–3.15 affichés
- [x] Anciennes branches supprimées (Dev, docs/mintlify, docs/pip-install-first, fix/review-3.2.0-fixes, fix/spec-audit-3.2.2, release/3.2.1, release/3.2.2, support/python-314-315) — il ne reste que `main`

### Incident CI du 18 déc. 2026 (diagnostiqué, pas un bug)
- Le run Tests sur le tag v3.2.3 a échoué sur `test (ubuntu-latest, 3.15)` à l'étape **checkout** : le runner GitHub ne pouvait pas joindre github.com (« Failed to connect to github.com port 443 »). Les tests ne se sont pas lancés. Même cause sur deux autres runs rouges de la soirée (Windows 3.12, lint — tous en échec au checkout).
- Le workflow Release a réussi de bout en bout (sa propre matrice, 3.15 inclus, est passée) et la 3.2.3 est publiée.
- [x] Re-run des jobs échoués : **Success** (10/10 jobs, job 3.15 Ubuntu vert en 5 min 32 s) — incident clos, confirmé transitoire

### Fichier d'audit ajouté au dépôt (18 déc. 2026, soir)
- Mathieux a poussé ce fichier dans `Docs/audit-ytap-2026-12-18.md` (commit 3e43bca « Added Audit docs with todo »).
- Le déploiement Mintlify a d'abord échoué : Mintlify parse tout Markdown du dépôt comme du MDX, et ce fichier contient des caractères incompatibles MDX.
- Correctif : `.mintignore` excluant `Docs/` (PR #12, mergée, commit 54fbc4b) — déploiement Mintlify de nouveau vert (12/12 checks). Branche `fix/mintignore-docs` supprimée après merge.
- [x] Exigence Windows + Linux notée comme règle permanente (CI double plateforme, machine Windows de Mathieux arbitre)

### Restant — pistes d'amélioration (non bloquantes, à décider)
- [ ] Découper `ytap/utils.py` (1 474 lignes) en modules : client API, lecture clavier, drivers mpv/VLC, UI
- [ ] Dédupliquer les messages répétés (« No YouTube API key… », « Failed to get an audio URL… », « Now Playing » via `_announce_and_play` aussi dans `play_playlist`)
- [ ] Source unique pour la version (`importlib.metadata` au lieu de `pyproject.toml` + `__init__.py`)
- [ ] Remonter `import tempfile` en tête de `tests/test_utils.py` ; constantes nommées pour les codes de retour fzf (130/0/1)
- [ ] Tests : `_configure`, chemins ctypes Windows, outil de couverture
- [ ] Nettoyage : paramètre `event_type` inutilisé, `is_mpv_installed()`/`is_vlc_installed()` inutilisés, ruff déclaré deux fois, `preview = true` du formateur, épingler les actions GitHub par SHA
- [ ] Robustesse : `next(title …)` avec défaut, resserrer les `except Exception`, mot de passe VLC hors ligne de commande
- [ ] Documenter ou retirer `install.sh` ; timeout du repli `input()` (limite du mécanisme, à traiter si un jour gênant)
- [ ] Aligner le quoting `pip install -e ".[dev]"` dans CONTRIBUTING
