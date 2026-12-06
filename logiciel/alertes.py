"""
Broutille — alertes sur le téléphone, même hors de la maison, par ntfy (appli gratuite,
Android et iPhone, sans compte).

Le téléphone s'abonne à un « sujet » : un nom long et tiré au hasard, connu seulement de
l'application et du téléphone (le QR code le contient). Broutille y publie :
  - une tortue n'est pas venue depuis N jours ;
  - une tortue a perdu 10 % de son poids ou plus ;
  - l'image du direct est figée ;
  - la surveillance s'est arrêtée sur une erreur.

Chaque alerte part une seule fois par épisode (alertes.json dans le dossier des visites) :
pas de rafale à chaque vérification ni après un redémarrage.
"""
import base64
import json
import secrets
import threading
import urllib.parse
import urllib.request
from datetime import date, timedelta
from pathlib import Path

import rapports
from i18n import t, tn

SERVEUR = "https://ntfy.sh"
FICHIER = "alertes.json"


def nouveau_sujet():
    """Nom de sujet impossible à deviner : c'est lui qui protège les alertes."""
    return "broutille-" + secrets.token_urlsafe(18).replace("_", "x").replace("-", "y")


def adresse_abonnement(serveur, sujet):
    return f"{serveur.rstrip('/')}/{sujet}"


def _entete(texte):
    """Valeur d'en-tête HTTP : telle quelle si elle est en ASCII, sinon encodée (RFC 2047, lue par ntfy)."""
    texte = " ".join(str(texte).split())
    try:
        texte.encode("ascii")
        return texte
    except UnicodeEncodeError:
        return "=?UTF-8?B?" + base64.b64encode(texte.encode("utf-8")).decode("ascii") + "?="


def reduire(source, cote=1280, qualite=80):
    """Photo jointe à une alerte : JPEG de 1280 px au plus (quelques centaines de Ko). source : chemin
    d'une image, ou image BGR (tableau numpy). None si elle est illisible."""
    import io
    from PIL import Image
    try:
        if hasattr(source, "shape"):
            img = Image.fromarray(source[..., ::-1].copy())
        else:
            with Image.open(source) as lue:
                lue.draft("RGB", (cote * 2, cote * 2))
                img = lue.convert("RGB")
        img.thumbnail((cote, cote))
        tampon = io.BytesIO()
        img.save(tampon, "JPEG", quality=qualite)
        return tampon.getvalue()
    except Exception:
        return None


def envoyer(serveur, sujet, titre, message, priorite=3, etiquettes=("turtle",), delai=10, image=None):
    """Publie une notification ; lève OSError si le serveur ne répond pas. image : octets JPEG joints
    (la photo s'affiche dans la notification ; le serveur public ntfy.sh la garde quelques heures)."""
    if image:
        req = urllib.request.Request(
            f"{serveur.rstrip('/')}/{urllib.parse.quote(sujet, safe='')}", data=image, method="PUT",
            headers={"User-Agent": "Broutille", "Filename": "broutille.jpg", "Content-Type": "image/jpeg",
                     "Title": _entete(titre), "Message": _entete(message), "Priority": str(int(priorite)),
                     "Tags": ",".join(etiquettes)})
        with urllib.request.urlopen(req, timeout=max(delai, 30)) as rep:
            if rep.status >= 300:
                raise OSError(t("ntfy : réponse {code}", code=rep.status))
        return
    corps = json.dumps({"topic": sujet, "title": titre, "message": message, "priority": int(priorite),
                        "tags": list(etiquettes)}).encode("utf-8")
    req = urllib.request.Request(serveur.rstrip("/") + "/", data=corps, method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": "Broutille"})
    with urllib.request.urlopen(req, timeout=delai) as rep:
        if rep.status >= 300:
            raise OSError(t("ntfy : réponse {code}", code=rep.status))


def a_envoyer(fiches, journal, aujourd_hui=None, jours_absence=3):
    """Alertes dues d'après les fiches et le journal : [(clé d'épisode, titre, message, priorité, étiquettes)].
    La clé d'épisode change quand la situation change (nouvelle visite, nouvelle pesée)."""
    aujourd_hui = aujourd_hui or date.today()
    derniere = {}
    for l in journal:
        for cle in (l.get("id_individu"), l.get("id_proposition")):   # visite à confirmer : elle a sans doute mangé
            if cle:
                derniere[cle] = max(derniere.get(cle, ""), l["date"])
    limite = (aujourd_hui - timedelta(days=jours_absence)).isoformat()
    sortie = []
    for cle, f in fiches.items():
        if f.get("provisoire") or f.get("hibernation"):
            continue
        vue = derniere.get(cle)
        if jours_absence and vue and vue < limite:
            jours = (aujourd_hui - date.fromisoformat(vue)).days
            sortie.append((f"absence:{cle}:{vue}", t("{nom} ne vient plus manger", nom=f["nom"]),
                           tn("Pas vue à la mangeoire depuis {n} jour (dernière visite le {date}).",
                              "Pas vue à la mangeoire depuis {n} jours (dernière visite le {date}).", jours,
                              date=t("{jour}/{mois}", jour=vue[8:10], mois=vue[5:7])), 4, ("turtle", "warning")))
        b = rapports.bilan_poids(f.get("pesees", []), aujourd_hui)
        if b and b["alerte"]:
            pire = min((e for e in (b["precedente"], b["mois"]) if e), key=lambda e: e["pct"])
            depuis = t("{jour}/{mois}", jour=pire["date"][8:10], mois=pire["date"][5:7])
            sortie.append((f"poids:{cle}:{b['dernier']['date']}", t("{nom} perd du poids", nom=f["nom"]),
                           t("Dernier poids : {poids}, {ecart} depuis le {date}. À surveiller.",
                             poids=rapports.poids_lisible(b["dernier"]["g"]), ecart=rapports.ecart_lisible(pire),
                             date=depuis), 4, ("turtle", "scales")))
    return sortie


class Alertes:
    """Envoi en arrière-plan, une fois par épisode. sur_erreur(texte) : appelé si l'envoi échoue."""

    def __init__(self, dossier, serveur, sujet, sur_erreur=lambda t: None, envoi=envoyer):
        self.dossier, self.serveur, self.sujet = Path(dossier), serveur, sujet
        self.sur_erreur, self.envoi = sur_erreur, envoi
        self._verrou = threading.Lock()

    @property
    def chemin(self):
        return self.dossier / FICHIER

    def _deja(self):
        try:
            return json.loads(self.chemin.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _retenir(self, deja):
        tmp = self.chemin.with_suffix(".tmp")
        tmp.write_text(json.dumps(deja, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.chemin)

    def signaler(self, episode, titre, message, priorite=3, etiquettes=("turtle",), image=None):
        """Envoie si cet épisode n'a pas encore été signalé ; renvoie True si envoyé.
        image : octets JPEG à joindre, ou fonction sans argument qui les donne (appelée seulement si
        l'alerte part vraiment)."""
        with self._verrou:
            deja = self._deja()
            sujet_alerte = episode.rsplit(":", 1)[0]       # « absence:t123 » : un seul épisode retenu par sujet
            if deja.get(sujet_alerte) == episode:
                return False
            try:
                if callable(image):
                    try:
                        image = image()
                    except Exception:       # photo introuvable : l'alerte part quand même
                        image = None
                if image:
                    try:
                        self.envoi(self.serveur, self.sujet, titre, message, priorite, etiquettes, image=image)
                    except OSError:         # photo refusée (trop lourde, pièces jointes coupées) : texte seul
                        self.envoi(self.serveur, self.sujet, titre, message, priorite, etiquettes)
                else:
                    self.envoi(self.serveur, self.sujet, titre, message, priorite, etiquettes)
            except OSError as e:
                self.sur_erreur(t("Alerte non envoyée : {erreur}", erreur=e))
                return False
            deja[sujet_alerte] = episode
            self._retenir(deja)
            return True

    def verifier(self, fiches, journal, jours_absence, photo=None):
        """photo(clé de la tortue) -> octets JPEG ou None : jointe à l'alerte de cette tortue."""
        return [ep for ep, *reste in a_envoyer(fiches, journal, jours_absence=jours_absence)
                if self.signaler(ep, *reste, image=(lambda c=ep.split(":")[1]: photo(c)) if photo else None)]

    def en_fond(self, fonction, *args):
        threading.Thread(target=fonction, args=args, daemon=True).start()
