# Plan de développement — toolbox `flightcompact`

Toolbox Python de conversion IGC → compact (`.fc`, `.fcpack`) et de reconstruction compact → IGC,
selon la spécification de [FORMAT.md](FORMAT.md).

## Choix techniques

- Projet `uv`, layout `src/`, Python ≥ 3.11.
- Dépendances : `numpy`, `zstandard` ; `pytest` ; `matplotlib` en option (tracés).
- Parseur et écrivain IGC maison : petit, et il faut maîtriser les extensions `I` et l'écriture.

## Modules

```
src/flightcompact/
  igc.py          lecture/écriture IGC (H, I, B) -> Track (tableaux numpy)
  geo.py          projection Mercator locale et inverse
  preprocess.py   nettoyage, trous, décollage/posé, vitesse, cap, taux de virage, vario
  segment.py      détection des phases (FORMAT § 4)
  fit_glide.py    simplification de polyligne 4D sous contrainte + stats par segment
  fit_thermal.py  ajustement de cylindre dérivant par morceaux sous contrainte
  model.py        dataclasses Flight / Phase, évaluation p(t), vérification des garanties
  codec.py        sérialisation binaire .fc (varints, CRC)
  pack.py         archive .fcpack (dictionnaire zstd, index)
  baseline.py     référence sans perte (deltas + zstd)
  metrics.py      métriques de similarité, score, débit–distorsion
  cli.py          fc encode | decode | eval | pack | inspect | plot
tests/
data/samples/     traces d'exemple (hors git)
```

## Jalons

| Jalon | Contenu | Critère de sortie |
|---|---|---|
| **M0** | Squelette du projet. 38 traces publiques variées via `scripts/fetch_samples.sh` (fichiers de test de `igc-xc-score` et `igc_lib` : une douzaine de loggers, périodes de 1 à 8 s, vols de 0,1 à 11 h, posés intermédiaires, fixes en double, 2 traces de planeur). | fait |
| **M1** | `FORMAT.md` v0. | fait |
| **M2** | `igc.py`, `geo.py`, `baseline.py`, métriques géométriques. | aller-retour IGC ↔ Track exact ; hypothèses IGC vérifiées (extensions, période) ; taille de la référence sans perte par vol |
| **M3** | `preprocess.py`, `segment.py`, `fc plot`. | phases tracées sur tous les exemples, seuils du § 4 calibrés à l'œil |
| **M4** | `fit_glide.py`, puis `fit_thermal.py`, repli `RAW`. | garanties du § 5 assertées sur tous les exemples |
| **M5** | `model.py`, `codec.py`, reconstruction IGC. | aller-retour modèle ↔ octets bit à bit ; IGC reconstruit relisible |
| **M6** | `pack.py`, CLI complète, banc débit–distorsion. | tableau par vol et courbes ; gel de `FORMAT.md` v1 |

L'aspiration de masse des traces est hors périmètre : elle dépend des conditions d'utilisation des
sites sources et se branchera sur `fc encode` / `fc pack`.

## Algorithmes clés

- **Vol droit** : simplification gloutonne à fenêtre ouvrante — on prolonge le segment courant tant que
  `eps_xt`, `eps_at` et `eps_v` tiennent pour tous les fixes couverts, sinon on pose un nœud. Les nœuds
  sont arrondis au mètre *avant* la vérification (boucle fermée).
- **Enroulage** : centre glissant (moyenne sur un tour), approché par une polyligne dans le temps sous
  `eps_c` et `eps_v` (même simplification que le vol droit) ; rayon moyen et cap cumulé par morceau ;
  si `eps_r` échoue, découpage du morceau en deux, récursivement. Durée minimale d'un morceau : un tour.
  Aucun ajustement non linéaire n'est nécessaire.
- **Repli** : si une phase ajustée coûte plus d'octets que son encodage `RAW`, ou si le découpage
  atteint la durée minimale sans satisfaire les garanties, elle est émise en `RAW`.

## Vérification

- Tests unitaires : varints et zigzag ; projection et inverse ; enroulages et polylignes synthétiques à
  vérité connue (paramètres retrouvés, garanties tenues) ; fichiers corrompus rejetés (CRC, version).
- Tests de bout en bout sur `data/samples/` : `encode → decode → eval`, aucune violation de borne,
  idempotence.
- Banc : par vol, taille `.fc`, ratio vs IGC et vs référence sans perte, métriques du § 9 ; courbes
  débit–distorsion en balayant les tolérances.
- Critère de réussite global : ratio nettement supérieur à la référence sans perte aux tolérances par
  défaut, sans aucune violation de borne.
