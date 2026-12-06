"""
Broutille — météo du jardin : température, humidité et pluie, affichées sur le direct, notées avec
chaque visite, et relevées toutes les dix minutes pour voir si les tortues mangent moins quand il
fait froid.

Deux sources, au choix dans les Réglages :
  - un service en ligne gratuit et sans compte (Open-Meteo), à partir du nom de votre commune ;
    seules sa latitude et sa longitude, arrondies au centième de degré (environ 1 km), sont envoyées ;
  - vos propres capteurs (boîtiers ESP32 de Broutille : sonde, pluviomètre), par leur adresse sur
    le réseau local ; ce qu'ils donnent remplace alors la valeur en ligne.

Relevés : meteo.csv dans le dossier des visites (date;heure;temp;humidite;pluie).
"""
import csv
import json
import os
import ssl
import subprocess
import threading
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime
from pathlib import Path

from i18n import nombre, t, tn

FICHIER = "meteo.csv"
COLONNES = ["date", "heure", "temp", "humidite", "pluie"]
PERIODE_S = 600
TRANCHES = [(None, 18), (18, 22), (22, 26), (26, 30), (30, None)]     # °C, moyenne de la journée (8 h – 18 h)
_verrou = threading.Lock()


def _json(url, delai=8):
    req = urllib.request.Request(url, headers={"User-Agent": "Broutille", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=delai) as rep:
            return json.loads(rep.read(200000).decode("utf-8"))
    except urllib.error.URLError as e:
        if not isinstance(e.reason, ssl.SSLCertVerificationError):
            raise
    # Sur certains PC, Python suit une chaîne de certificats périmée du magasin de Windows et refuse
    # un serveur pourtant en règle. On ne désactive jamais la vérification : on redemande avec curl.exe
    # de Windows, qui vérifie le certificat par le système lui-même.
    curl = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "curl.exe"
    if not curl.exists():
        raise OSError("certificat refusé")
    try:
        r = subprocess.run([str(curl), "--silent", "--fail", "--max-time", str(int(delai) + 4), "--proto", "=https",
                            "--user-agent", "Broutille", "--header", "Accept: application/json", url],
                           capture_output=True, timeout=delai + 8, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError) as e:
        raise OSError(str(e)) from None
    if r.returncode != 0:
        raise OSError(f"curl {r.returncode}")
    return json.loads(r.stdout[:200000].decode("utf-8"))


def chercher_lieu(nom, langue="fr"):
    """[(libellé, latitude, longitude)] des communes de ce nom ; OSError sans réseau."""
    nom = nom.strip()
    if len(nom) < 2:
        return []
    try:
        d = _json("https://geocoding-api.open-meteo.com/v1/search?count=6&format=json&language="
                  + urllib.parse.quote(langue) + "&name=" + urllib.parse.quote(nom))
    except ValueError as e:
        raise OSError(str(e)) from None
    sortie = []
    for r in d.get("results") or []:
        libelle = ", ".join(x for x in (r.get("name"), r.get("admin1"), r.get("country")) if x)
        sortie.append((libelle, round(float(r["latitude"]), 2), round(float(r["longitude"]), 2)))
    return sortie


def lire_en_ligne(lat, lon):
    """{"temp", "humidite", "pluie"} d'Open-Meteo pour ce point ; OSError sans réseau."""
    try:
        d = _json(f"https://api.open-meteo.com/v1/forecast?latitude={float(lat):.2f}&longitude={float(lon):.2f}"
                  "&current=temperature_2m,relative_humidity_2m,precipitation&timezone=auto")
        c = d["current"]
        return {"temp": float(c["temperature_2m"]), "humidite": float(c["relative_humidity_2m"]),
                "pluie": float(c.get("precipitation") or 0.0)}
    except (ValueError, KeyError, TypeError) as e:
        raise OSError(str(e)) from None


def lire_capteur(url, delai=4):
    """Valeurs d'un boîtier du réseau local (JSON) : température, humidité, pluie de la dernière heure.
    Les noms de champs des boîtiers Broutille et les plus courants sont reconnus ; {} s'il ne donne rien."""
    url = url.strip()
    if not url:
        return {}
    if "://" not in url:
        url = "http://" + url
    if urllib.parse.urlsplit(url).scheme not in ("http", "https"):
        return {}
    try:
        d = _json(url, delai)
    except (OSError, ValueError):
        return {}
    if not isinstance(d, dict):
        return {}
    sortie = {}
    for cle, noms in (("temp", ("temperature", "temp", "temp_c", "t")), ("humidite", ("humidite", "humidity", "hum", "h")),
                      ("pluie", ("mm_1h", "pluie_1h", "pluie", "rain_1h", "rain"))):
        for nom in noms:
            try:
                if nom in d and d[nom] is not None:
                    v = float(d[nom])
                    if -60 <= v <= 500:
                        sortie[cle] = v
                        break
            except (TypeError, ValueError):
                continue
    return sortie


def lire(cfg):
    """Météo actuelle selon les réglages (dict cfg : meteo_lat, meteo_lon, meteo_capteurs) ; {} si rien."""
    m = {}
    if cfg.get("meteo_lat") is not None and cfg.get("meteo_lon") is not None:
        try:
            m.update(lire_en_ligne(cfg["meteo_lat"], cfg["meteo_lon"]))
        except OSError:
            pass
    for url in str(cfg.get("meteo_capteurs") or "").replace(";", ",").split(","):
        m.update(lire_capteur(url))             # vos capteurs priment sur le service en ligne
    return m


def texte(m):
    """« 24 °C · 65 % · pluie 0,4 mm » ; "" sans donnée."""
    if not m:
        return ""
    morceaux = []
    if m.get("temp") is not None:
        morceaux.append(t("{n} °C", n=nombre(m["temp"], 1)))
    if m.get("humidite") is not None:
        morceaux.append(t("{n} % d'humidité", n=f"{m['humidite']:.0f}"))
    if m.get("pluie"):
        morceaux.append(t("pluie {n} mm", n=nombre(m["pluie"], 1)))
    return "  ·  ".join(morceaux)


def noter(dossier, m, maintenant=None):
    """Ajoute un relevé à meteo.csv."""
    if not m:
        return
    maintenant = maintenant or datetime.now()
    chemin = Path(dossier) / FICHIER
    with _verrou:
        chemin.parent.mkdir(parents=True, exist_ok=True)
        nouveau = not chemin.exists()
        with open(chemin, "a", newline="", encoding="utf-8") as f:
            w = csv.writer(f, delimiter=";")
            if nouveau:
                w.writerow(COLONNES)
            w.writerow([f"{maintenant:%Y-%m-%d}", f"{maintenant:%H:%M}"]
                       + ["" if m.get(c) is None else f"{m[c]:.1f}" for c in ("temp", "humidite", "pluie")])


def lire_releves(dossier):
    """[{"date", "heure", "temp", "humidite", "pluie"}] ; lignes abîmées ignorées."""
    chemin = Path(dossier) / FICHIER
    sortie = []
    try:
        with open(chemin, encoding="utf-8", errors="replace", newline="") as f:
            for l in csv.DictReader(f, delimiter=";", restval=""):
                try:
                    date.fromisoformat(l.get("date") or "")
                    sortie.append({"date": l["date"], "heure": l.get("heure") or "",
                                   **{c: (float(l[c]) if l.get(c) not in (None, "") else None)
                                      for c in ("temp", "humidite", "pluie")}})
                except (ValueError, TypeError):
                    continue
    except OSError:
        pass
    return sortie


def libelle_tranche(bas, haut):
    if bas is None:
        return t("moins de {n} °C", n=haut)
    if haut is None:
        return t("{n} °C et plus", n=bas)
    return t("{a} à {b} °C", a=bas, b=haut)


def repas_selon_temperature(journal, releves, secondes=lambda l: float(l.get("duree_s") or 0)):
    """Les tortues mangent-elles moins quand il fait froid ? Par tranche de température moyenne de la
    journée (relevés de 8 h à 18 h) : [(libellé, jours, minutes à table par jour, visites par jour)].
    Seuls les jours qui ont des relevés comptent ; une tranche sans jour est omise."""
    par_jour = {}
    for r in releves:
        if r["temp"] is not None and "08:00" <= r["heure"] < "18:00":
            par_jour.setdefault(r["date"], []).append(r["temp"])
    temps, visites = {}, {}
    for l in journal:
        if l.get("date") in par_jour:
            temps[l["date"]] = temps.get(l["date"], 0.0) + secondes(l)
            visites[l["date"]] = visites.get(l["date"], 0) + 1
    sortie = []
    for bas, haut in TRANCHES:
        jours = [j for j, v in par_jour.items()
                 if (bas is None or sum(v) / len(v) >= bas) and (haut is None or sum(v) / len(v) < haut)]
        if jours:
            sortie.append((libelle_tranche(bas, haut), len(jours),
                           sum(temps.get(j, 0.0) for j in jours) / 60 / len(jours),
                           sum(visites.get(j, 0) for j in jours) / len(jours)))
    return sortie


def resume_tranches(lignes):
    """Phrase de conclusion, ou "" s'il n'y a pas deux tranches à comparer."""
    if len(lignes) < 2:
        return ""
    froid, chaud = lignes[0], max(lignes, key=lambda l: l[2])
    if chaud is froid or chaud[2] <= 0:
        return ""
    ecart = 1 - froid[2] / chaud[2]
    if ecart < 0.2:
        return t("Pas de différence nette selon la température pour l'instant.")
    return tn("Par temps frais ({froid}), elles mangent {pct} % de moins que par {chaud} ({n} jour comparé).",
              "Par temps frais ({froid}), elles mangent {pct} % de moins que par {chaud} ({n} jours comparés).",
              froid[1] + chaud[1], froid=froid[0], chaud=chaud[0], pct=f"{100 * ecart:.0f}")
