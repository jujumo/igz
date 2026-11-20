# FORMAT — représentation compacte de vols de parapente

Version du document : v0 (avant implémentation). Les valeurs numériques marquées *(à calibrer)* sont des
points de départ, à ajuster sur des traces réelles avant de figer la v1.

## 1. Objet

Un vol enregistré en IGC est une suite de points GPS, typiquement un par seconde. Ce document définit :

1. un **modèle de vol** par phases (enroulage, vol droit balistique, cheminement) ;
2. les **garanties** que l'encodeur doit respecter (perte bornée, paramétrable) ;
3. un **format binaire par vol** (`.fc`) et une **archive de corpus** (`.fcpack`) ;
4. la **reconstruction** vers IGC et les **métriques de similarité** qui mesurent la perte.

Le format est **avec perte, à erreur bornée**. Il n'a pas vocation à remplacer l'IGC comme preuve de vol :
la signature (`G`) est perdue et un IGC reconstruit n'est pas validable.

### 1.1 Ce que contient un IGC

| Enregistrement | Contenu | Sort dans le format compact |
|---|---|---|
| `A` | identifiant du logger | métadonnée optionnelle |
| `H` | date, pilote, voile, datum… | date conservée ; voile, logger, site optionnels ; pilote exclu par défaut |
| `I` | déclare les extensions des fixes `B` | lu pour décoder les extensions, non conservé |
| `B` | un fix : heure UTC (1 s), latitude et longitude (0,001′ ≈ 1,85 m), validité `A`/`V`, altitude barométrique et altitude GNSS (1 m) | modélisé par phases |
| `G` | signature | perdue |
| autres (`C`, `E`, `K`, `L`, `F`) | tâche, événements, commentaires | ignorés |

Un fix `B` standard **ne contient pas de vecteur vitesse**. Certains loggers ajoutent des extensions
déclarées par l'enregistrement `I` (`GSP` vitesse sol, `TRT` route vraie, `TAS`, `VAR`, `FXA` précision),
mais elles ne sont pas requises ici : vitesse, cap et vario sont dérivés des positions par différences.

Constat sur les 38 traces d'exemple (`scripts/fetch_samples.sh`) :

- `GSP` (vitesse sol) n'est présent que dans 5 traces, `TRT` (route) dans 4 : inutilisables comme source générale ;
- `LAD`/`LOD` (décimales supplémentaires de latitude et longitude, logger XCTrack) sont présents dans
  14 traces : le parseur doit les lire, la résolution réelle est alors meilleure que 1,85 m ;
- l'altitude barométrique est absente (zéro partout) dans 6 traces ; l'altitude GNSS est toujours présente,
  hormis quelques fixes invalides (`V`) ;
- la période d'échantillonnage est de 1 s dans 33 traces, sinon 3, 5 ou 8 s ; une trace a des fixes en double (même seconde).

### 1.2 Vocabulaire

- **Fix** : un point GPS horodaté de la trace d'origine.
- **Phase** : intervalle de temps du vol décrit par un seul modèle.
- **Enroulage** (`THERMAL`) : le pilote tourne en cercles, en général pour monter dans un thermique.
- **Vol droit** : tout le reste du vol utile. Deux sous-catégories :
  - **balistique** (`GLIDE_BALLISTIC`) : masse d'air inactive, la voile plane à vitesse et taux de chute quasi constants ;
  - **cheminement** (`GLIDE_ACTIVE`) : masse d'air active, le pilote suit des lignes porteuses, le vario et le cap fluctuent.
- **Nœud** : point `(x, y, z, t)` à la frontière de deux segments ou de deux phases.

## 2. Repère, unités, quantification

- **Temps** : secondes entières depuis `t0` (heure UTC du premier fix encodé).
- **Position horizontale** : mètres entiers dans une projection **Mercator locale** centrée sur l'origine
  `(lat0, lon0)` (premier fix encodé), sur une sphère de rayon `R_T = 6 371 000 m` :

  ```
  x = R_T · cos(lat0) · (lon − lon0)                      (vers l'est, angles en radians)
  y = R_T · cos(lat0) · (ψ(lat) − ψ(lat0))                (vers le nord)
  ψ(φ) = ln(tan(π/4 + φ/2))
  ```

  La projection est exactement inversible et conforme : un cercle reste un cercle. L'échelle locale vaut
  `k = cos(lat0)/cos(lat)` (≈ 1,5 % d'écart à 100 km au nord ou au sud de l'origine à 45° de latitude).
  Les tolérances du § 5 s'expriment en mètres projetés ; la distance réelle vaut la distance projetée divisée par `k`.
- **Altitude** : mètres entiers. Une seule altitude est modélisée, l'**altitude de référence** : GNSS par
  défaut, barométrique si le GNSS est absent ou invalide. L'autre altitude est reconstruite par un
  décalage affine dans le temps (§ 6.2).
- **Angles** : angle mathématique, origine à l'est, sens trigonométrique (anti-horaire vu de dessus).

La résolution de 1 m / 1 s est du même ordre que celle de l'IGC et très inférieure au bruit GPS.

## 3. Modèle de vol

Un vol est un en-tête suivi d'une **suite de phases contiguës dans le temps**. L'état courant est le nœud
entier `(t, x, y, z)`. Chaque phase part de l'état courant et le fait avancer ; l'état final d'une phase est
l'état initial de la suivante.

**Encodage en boucle fermée** : l'encodeur ajuste chaque phase à partir de l'état *reconstruit* (quantifié)
de la précédente, et mesure toujours les erreurs par rapport à la trace d'origine en coordonnées absolues.
Les erreurs de quantification ne s'accumulent donc pas le long du vol.

### 3.1 Types de phase

| Code | Type | Modèle |
|---|---|---|
| 0 | `GROUND` | immobile pendant `dt` |
| 1 | `GLIDE_BALLISTIC` | polyligne 4D |
| 2 | `GLIDE_ACTIVE` | polyligne 4D |
| 3 | `THERMAL` | cylindre dérivant par morceaux |
| 4 | `RAW` | fixes en deltas (repli) |
| 5 | `GAP` | trou d'enregistrement |

### 3.2 Vol droit : `GLIDE_BALLISTIC` et `GLIDE_ACTIVE`

Une phase de vol droit est une **polyligne** de `n ≥ 1` segments. Chaque segment relie le nœud précédent
`A = (t_a, x_a, y_a, z_a)` au nœud `B`, avec interpolation linéaire de la position et de l'altitude dans le temps :

```
u = (t − t_a) / (t_b − t_a)
p̂(t) = A_xy + u · (B_xy − A_xy)          ẑ(t) = z_a + u · (z_b − z_a)
```

Chaque segment a donc une vitesse sol et une vitesse verticale constantes.

Les deux sous-types ont la **même structure** ; ils diffèrent par leur étiquette et par les statistiques
attachées à chaque segment :

- balistique : vitesse sol `[v_min, v_max]` et écart latéral maximal `xt_max` ;
- cheminement : les mêmes, plus la plage de vitesse verticale `[vz_min, vz_max]`.

Une masse d'air inactive donne peu de nœuds (longs segments rectilignes à taux de chute constant), une
masse d'air active en donne davantage : la compression s'adapte d'elle-même, l'étiquette sert surtout
aux modèles en aval.

### 3.3 Enroulage : `THERMAL`

Une phase d'enroulage est un **cylindre dérivant par morceaux**. La trajectoire exacte de la voile sur
le cylindre n'est **pas** modélisée : seuls comptent l'axe, le rayon et la montée. La phase porte :

- la position initiale du centre `c0`, relative au nœud d'entrée ;
- `n ≥ 1` morceaux, chacun avec : durée `dt`, déplacement du centre `(dcx, dcy)`, rayon `R`,
  nombre de tours signé `turns` (positif = virage à gauche, sens trigonométrique), gain d'altitude `dz` ;
- un nœud de sortie explicite.

Dans un morceau débutant à l'instant `t_s` avec centre `c_s` et altitude `z_s`, pour `τ = t − t_s` :

```
c(t) = c_s + (dcx, dcy) · τ/dt                 dérive  w  = (dcx, dcy)/dt
ẑ(t) = z_s + dz · τ/dt                          vitesse verticale  Vz = dz/dt
la voile est à la distance R de c(t), à une position angulaire non spécifiée
```

Le centre et l'altitude sont continus d'un morceau au suivant ; le rayon est constant par morceau.

Les trois grandeurs caractéristiques d'un enroulage se lisent directement par morceau :
**vitesse de montée** `Vz`, **rayon** `R`, **dérive** `w` (estimation du vent à l'altitude du morceau).
`turns` est descriptif (sens de rotation, cadence) et sert à synthétiser une trajectoire plausible à la
reconstruction (§ 8).

Le **nœud de sortie** est stocké explicitement (déplacement depuis l'entrée) : c'est le point réel où
la voile quitte l'enroulage, d'où part la phase suivante.

### 3.4 `RAW`, `GAP`, `GROUND`

- `RAW` : suite de fixes quantifiés, codés en deltas du second ordre. Utilisé quand aucun modèle ne
  respecte les garanties (wing-overs, 360 engagés, aberrations GPS) ou quand il coûterait plus d'octets que les fixes bruts.
- `GAP` : trou dans l'enregistrement d'origine (durée supérieure à `GAP_MIN`). Porte le saut d'état
  `(dt, dx, dy, dz)` ; aucun fix n'est reconstruit dans le trou.
- `GROUND` : immobile. Par défaut, le sol avant le décollage et après l'atterrissage est **tronqué** et
  `GROUND` ne sert qu'aux posés intermédiaires.

## 4. Segmentation en phases

Grandeurs dérivées (lissage sur `W_s`) : vitesse sol `v`, cap `ψ`, taux de virage `ψ̇`, vitesse verticale `Vz`.

| Paramètre | Rôle | Valeur initiale *(à calibrer)* |
|---|---|---|
| `W_s` | fenêtre de lissage des dérivées | 5 s |
| `V_OUT`, `VZ_OUT` | rejet des fixes aberrants (vitesse implicite) | 40 m/s, 25 m/s |
| `GAP_MIN` | trou d'enregistrement | 3 périodes d'échantillonnage, au moins 10 s |
| `V_TAKEOFF`, `T_TAKEOFF` | décollage / posé : vitesse sol tenue pendant une durée | 3 m/s, 10 s |
| `TR_IN` | entrée en enroulage : `|ψ̇|` de signe constant | ≥ 12 °/s |
| `TR_OUT`, `T_OUT` | sortie d'enroulage : `|ψ̇|` sous le seuil pendant une durée | < 6 °/s, 5 s |
| `TURNS_MIN` | cap cumulé minimal pour valider un enroulage | 1,5 tour |
| `SIG_VZ` | balistique si l'écart-type de `Vz` autour de sa tendance (fenêtre `W_a`) est sous le seuil | 0,4 m/s |
| `SIG_HDG` | balistique si l'écart-type du cap (fenêtre `W_a`) est sous le seuil | 10° |
| `W_a`, `T_GLIDE_MIN` | fenêtre d'activité, durée minimale d'une sous-phase de vol droit | 20 s, 20 s |

Algorithme :

1. Nettoyage : fixes `V` et aberrants écartés, trous repérés, décollage et posé détectés.
2. Enroulages : intervalles où le taux de virage garde son signe au-dessus de `TR_IN` (hystérésis
   `TR_OUT`/`T_OUT`), validés si le cap cumulé dépasse `TURNS_MIN`.
3. Le reste est du vol droit, découpé en balistique / cheminement selon `SIG_VZ` et `SIG_HDG`,
   les sous-phases plus courtes que `T_GLIDE_MIN` étant fusionnées avec leur voisine.
4. Ajustement de chaque phase sous contrainte (§ 5), avec repli en `RAW`.

La segmentation n'affecte **pas** la validité des garanties, seulement la compacité et la pertinence
des étiquettes : une phase mal classée est simplement découpée plus finement ou repliée en `RAW`.

## 5. Garanties

Les tolérances sont choisies à l'encodage et **écrites dans l'en-tête**. Un fichier `.fc` conforme
respecte toutes les inégalités ci-dessous pour chaque fix valide de la trace d'origine (après nettoyage).

| Tolérance | Porte sur | Défaut *(à calibrer)* |
|---|---|---|
| `eps_xt` | écart latéral au segment (vol droit) | 25 m |
| `eps_at` | écart longitudinal synchronisé (vol droit) | 50 m |
| `eps_v` | altitude (toutes phases) | 10 m |
| `eps_c` | axe du cylindre d'enroulage | 25 m |
| `eps_r` | rayon du cylindre d'enroulage | 5 m |

### 5.1 Vol droit

Pour chaque fix `i` d'un segment `[A, B]`, de position `p_i` à l'instant `t_i`, avec `e = (B − A)/|B − A|` :

```
xt_i = distance de p_i à la droite (AB)            ≤ eps_xt
at_i = | (p_i − p̂(t_i)) · e |                      ≤ eps_at
     | z_i − ẑ(t_i) |                              ≤ eps_v
```

Segment dégénéré (`A = B`) : `|p_i − A| ≤ eps_xt`. Conséquence : l'erreur horizontale synchronisée est
bornée par `√(eps_xt² + eps_at²)`.

`eps_at` borne l'avance ou le retard le long du segment, donc l'écart entre la vitesse réelle et la
vitesse constante du segment. Chaque segment porte en outre ses **bornes mesurées**, arrondies de façon
conservative (minimum vers le bas, maximum vers le haut) :

- `v_min`, `v_max` : vitesse sol sur fenêtre `W_s` ;
- `xt_max` : écart latéral maximal effectivement atteint ;
- `vz_min`, `vz_max` (cheminement seulement) : vitesse verticale sur fenêtre `W_s`.

C'est la formulation « plage de vitesse + écart maximal au segment idéal » : la tolérance globale pilote
le découpage, les bornes par segment disent ce qui s'est réellement passé.

### 5.2 Enroulage

La garantie porte sur le **cylindre** (axe, rayon, montée), pas sur la position de chaque fix.

Soit `T = dt/|turns|` la période d'un tour dans le morceau. Le **centre de référence** `ĉ(t_i)` est la
moyenne des positions d'origine sur la fenêtre `[t_i − T/2, t_i + T/2]` ; il n'est défini que si la
fenêtre tient dans la phase.

```
| ĉ(t_i) − c(t_i) |                                           ≤ eps_c     (fixes où ĉ est défini)
| z_i − ẑ(t_i) |                                              ≤ eps_v     (tous les fixes)
| moyenne_i |p_i − ĉ(t_i)|  −  R |                            ≤ eps_r     (par morceau)
| cap cumulé d'origine − 2π · Σ turns |                       ≤ π         (par phase, soit ½ tour)
```

Chaque morceau porte en outre sa **dispersion radiale mesurée** `r_dev = max_i | |p_i − c(t_i)| − R |`,
arrondie vers le haut : tous les fixes du morceau sont dans la couronne `R ± r_dev` autour de l'axe.
C'est l'équivalent, pour l'enroulage, de l'écart maximal au segment idéal du vol droit.

### 5.3 Autres phases

- `RAW` : exact à la quantification près (0,5 m en position projetée et en altitude).
- `GROUND` : `|p_i − P| ≤ eps_xt` et `|z_i − z| ≤ eps_v`.
- `GAP` : aucun fix, aucune garantie.

## 6. Format binaire par vol (`.fc`)

### 6.1 Conventions

- `u8`, `u32le` : entiers non signés de 1 et 4 octets (little-endian).
- `uv` : entier non signé en **LEB128** (7 bits par octet, bit de poids fort = continuation).
- `sv` : entier signé, encodage **zigzag** puis LEB128.
- Tout champ réservé vaut 0 ; un décodeur rejette une version ou un type de phase qu'il ne connaît pas.

### 6.2 En-tête

| Champ | Type | Description |
|---|---|---|
| `magic` | 4 octets | `FLTC` |
| `version` | `u8` | 1 |
| `flags` | `u8` | bit 0 `STATS` : statistiques par segment et par morceau présentes ; bit 1 `ALT_BARO` : l'altitude de référence est barométrique (sinon GNSS) ; bit 2 `ALT2` : seconde altitude reconstructible ; bit 3 `TRIMMED` : sol initial et final tronqués ; bit 4 `META` : bloc de métadonnées présent |
| `date` | `uv` | jours depuis le 2000-01-01 (UTC) |
| `t0` | `uv` | secondes depuis 00:00 UTC |
| `lat0`, `lon0` | `sv`, `sv` | origine, en 1/60000° (unité IGC), nord et est positifs |
| `z0` | `sv` | altitude de référence initiale, m |
| `period` | `uv` | période d'échantillonnage nominale de la source, s |
| `eps_xt`, `eps_at`, `eps_v`, `eps_c`, `eps_r` | 5 × `uv` | tolérances, m |
| `alt2_off`, `alt2_drift` | `sv`, `sv` | si `ALT2` : `alt2(t) = alt_ref(t) + alt2_off + alt2_drift · (t − t0)/3600`, en m et m/h |
| `src_hash` | 8 octets | 8 premiers octets du SHA-256 du fichier IGC source |
| métadonnées | | si `META` : `n` (`uv`), puis `n` × { `tag` (`u8`), `len` (`uv`), `len` octets UTF-8 } |
| `n_phases` | `uv` | nombre de phases |

Tags de métadonnées : 1 = modèle de voile, 2 = logger, 3 = site de décollage, 4 = classe de voile,
5 = pilote (jamais écrit par défaut). Un décodeur ignore les tags inconnus.

### 6.3 Phases

Chaque phase commence par un octet : bits 0–2 = type (§ 3.1), bits 3–7 réservés.

**`GLIDE_BALLISTIC` (1), `GLIDE_ACTIVE` (2)**

| Champ | Type | Description |
|---|---|---|
| `n` | `uv` | nombre de segments, ≥ 1 |
| par segment : `dt` | `uv` | durée, s, ≥ 1 |
| `dx`, `dy`, `dz` | 3 × `sv` | déplacement du nœud final par rapport au nœud précédent, m |
| `v_min`, `v_max` | `u8`, `u8` | si `STATS` : vitesse sol, pas de 0,5 m/s, saturée à 255 |
| `xt_max` | `u8` | si `STATS` : écart latéral maximal, m, saturé à 255 |
| `vz_min`, `vz_max` | `i8`, `i8` | si `STATS` et type 2 : vitesse verticale, pas de 0,1 m/s, saturée à ±127 |

**`THERMAL` (3)**

| Champ | Type | Description |
|---|---|---|
| `n` | `uv` | nombre de morceaux, ≥ 1 |
| `cx0`, `cy0` | 2 × `sv` | centre initial par rapport au nœud d'entrée, m |
| par morceau : `dt` | `uv` | durée, s, ≥ 1 |
| `dcx`, `dcy` | 2 × `sv` | déplacement du centre, m |
| `R` | `uv` | rayon, m |
| `turns` | `sv` | nombre de tours signé, pas de 1/4 de tour |
| `dz` | `sv` | gain d'altitude, m |
| `r_dev` | `u8` | si `STATS` : dispersion radiale maximale, m, arrondie vers le haut, saturée à 255 |
| `ex`, `ey` | 2 × `sv` | après le dernier morceau : nœud de sortie par rapport au nœud d'entrée, m |

Le temps et l'altitude de sortie sont les sommes des `dt` et des `dz`.

**`RAW` (4)**

| Champ | Type | Description |
|---|---|---|
| `n` | `uv` | nombre de fixes, ≥ 1 |
| par fix : `dt` | `uv` | temps depuis le fix précédent, s |
| `ddx`, `ddy`, `ddz` | 3 × `sv` | delta du second ordre : `d_i − d_{i−1}`, avec `d_i = p_i − p_{i−1}` et `d_0 = 0` au début de la phase |

**`GAP` (5)** : `dt` (`uv`), `dx`, `dy`, `dz` (3 × `sv`). **`GROUND` (0)** : `dt` (`uv`).

### 6.4 Fin de fichier

`crc32` (`u32le`) : CRC-32 (polynôme IEEE) de tous les octets précédents.

### 6.5 Taille attendue

Estimations, à confirmer par mesure : un segment de vol droit coûte 6 à 10 octets, un morceau d'enroulage
6 à 9 octets. Pour un vol de 3 h à 1 Hz (≈ 400 ko en IGC, ≈ 15–25 ko en sans-perte deltas + zstd),
on vise 2 à 5 ko aux tolérances par défaut. La référence sans perte est mesurée systématiquement : le
format par phases doit la battre nettement pour justifier sa perte.

## 7. Archive de corpus (`.fcpack`)

Les fichiers `.fc` sont trop petits pour qu'un compresseur généraliste y gagne seul ; regroupés, ils
partagent beaucoup de structure. L'archive contient :

| Bloc | Contenu |
|---|---|
| Préambule | magic `FLTP`, version (`u8`) |
| Dictionnaire | longueur (`uv`) puis dictionnaire zstd entraîné sur un échantillon du corpus (longueur 0 = aucun) |
| Blobs | chaque `.fc` compressé individuellement en zstd avec le dictionnaire |
| Index | par vol : offset, taille, date, `t0`, durée, origine, boîte englobante, `src_hash` |
| Pied | offset de l'index (`u64le`), nombre de vols (`u32le`), `crc32` de l'index |

Chaque vol est compressé indépendamment : **accès aléatoire** par l'index, lecture d'un vol sans
décompresser les autres. Un ajout réécrit seulement l'index et le pied. L'index permet de filtrer par
date, zone ou durée sans décoder les vols, et `src_hash` de dédoublonner.

## 8. Reconstruction vers IGC

Le décodeur évalue le modèle aux instants `t0 + k · period` et produit :

- `AXXX` (code constructeur réservé aux enregistreurs non homologués) ;
- `HFDTE` (date), `HFDTM100GPSDATUM:WGS-1984`, et les `H` correspondant aux métadonnées présentes ;
- un enregistrement `L` indiquant que la trace est reconstruite, avec la version du format et les tolérances ;
- un `B` par instant, validité `A`, altitudes selon l'altitude de référence et `ALT2` (0 si absente) ;
- aucun fix dans les `GAP`, aucun enregistrement `G`.

Les instants d'origine irréguliers ne sont pas conservés : la reconstruction est à cadence régulière.

**Enroulages.** Le format ne fixe pas la position sur le cylindre ; le décodeur synthétise une hélice
plausible, de façon déterministe :

- l'angle part de celui du nœud d'entrée vu du centre, arrive à celui du nœud de sortie, et varie
  linéairement dans le temps en faisant le nombre de tours entier le plus proche de `Σ turns`, dans le sens de `turns` ;
- la distance au centre vaut `R` du morceau courant, raccordée linéairement sur un quart de tour aux
  distances réelles des nœuds d'entrée et de sortie, et entre morceaux ;
- centre et altitude suivent le modèle (§ 3.3).

La trace reconstruite est continue et respecte le cylindre, mais sa position angulaire est arbitraire :
elle ne doit pas être comparée point à point à l'origine (§ 9).

## 9. Métriques de similarité

La perte se mesure entre la trace d'origine (nettoyée) et la trace reconstruite, évaluée aux instants des fixes d'origine.

| Famille | Métrique | Ce qu'elle détecte |
|---|---|---|
| Géométrie synchronisée | erreur verticale (tout le vol) et horizontale (**hors enroulages**) : RMS, p95, max | écart point à point |
| Géométrie non synchronisée | distance de Fréchet discrète, hors enroulages | écart de forme, insensible à un décalage le long de la trace |
| Cylindres | par enroulage : erreur du centre glissant (RMS, max), erreur de rayon, `r_dev` | fidélité de l'axe et du rayon, sans dépendre de la position angulaire |
| Dynamique | RMSE et corrélation du vario lissé sur 10 s ; erreur de vitesse sol et de cap (hors enroulages) | ce que « voit » un modèle entraîné sur les dérivées |
| Phases | IoU temporel des enroulages après re-segmentation de la trace reconstruite | stabilité de la structure du vol |
| Thermiques | par enroulage : erreur de gain, de `Vz` moyenne, de rayon, de dérive | fidélité des paramètres physiques |
| Vol | distance parcourue, altitude maximale, gain cumulé, distance XC | grandeurs de synthèse |

**Score composite** : chaque erreur `e_i` est rapportée à une échelle `τ_i` (erreur jugée « sensible »), puis

```
S = exp( − Σ w_i · e_i / τ_i )        S ∈ ]0, 1],   S = 1 pour une reconstruction parfaite
```

Les poids `w_i` (somme 1) et les échelles `τ_i` sont fixés une fois et versionnés avec ce document *(à calibrer)*.
`S` sert à comparer des réglages ; l'outil de décision reste la **courbe débit–distorsion** : octets par
heure de vol en fonction de chaque métrique, en balayant les tolérances.

**Contrôles de conformité** (binaires, hors score) :

- toutes les inégalités du § 5 sont vérifiées avec les tolérances de l'en-tête ;
- idempotence : ré-encoder une trace reconstruite donne un modèle équivalent (mêmes phases, paramètres égaux à la quantification près).
