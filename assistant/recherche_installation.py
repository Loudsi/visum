"""Installation rejouable de la recherche sémantique (lot N15) : `assistant recherche installer [--a-sec] [--forcer]`.

Crée le venv (hors git), installe les versions épinglées (`recherche-requirements.txt`), télécharge le modèle ONNX
quantifié et son tokenizer (reprise, somme sha256 vérifiée puis enregistrée), puis un test de fumée (deux phrases FR / EN
proches, une troisième sans rapport). Idempotent : rien n'est refait si tout est en place. Réseau : huggingface.co, pypi.org.
"""
import json
import os
import subprocess
import sys
import time
import urllib.request

from . import embeddings as emb
from .noyau import recherche as rch

RACINE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REQUIREMENTS = os.path.join(RACINE, "recherche-requirements.txt")
URL = "https://huggingface.co/%s/resolve/main/%s"
FICHIERS_DISTANTS = {emb.FICHIER_MODELE: "onnx/model_quantized.onnx", emb.FICHIER_TOKENIZER: "tokenizer.json"}
# sommes sha256 vérifiées au téléchargement (relevées le 16/10/2026)
SOMMES = {
    "multilingual-e5-small": {emb.FICHIER_MODELE: "f80102d3f2a1229f387d3c81909990d8945513e347b0eab049f7de3c6f98c193",
                              emb.FICHIER_TOKENIZER: "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39"},
    "paraphrase-multilingual-MiniLM-L12-v2": {
        emb.FICHIER_MODELE: "66fc00f5f29afcaff34092e1bdd20008ca3918265a82fb9695a551e510cc4ebc",
        emb.FICHIER_TOKENIZER: "b60b6b43406a48bf3638526314f3d232d97058bc93472ff2de930d43686fa441"}}


def somme_fichier(chemin):
    import hashlib
    h = hashlib.sha256()
    with open(chemin, "rb") as f:
        for bloc in iter(lambda: f.read(1 << 20), b""):
            h.update(bloc)
    return h.hexdigest()


def taille_dossier(chemin):
    total = 0
    for racine, _, fichiers in os.walk(chemin):
        for f in fichiers:
            try:
                total += os.path.getsize(os.path.join(racine, f))
            except OSError:
                pass
    return total


def versions_venv(r):
    try:
        sortie = subprocess.run([r.python, "-I", "-c", "import importlib.metadata as m;print(' '.join('%s==%s'%(n,m.version(n)) "
                                "for n in ('numpy','onnxruntime','tokenizers')))"], capture_output=True, text=True, timeout=30)
        return sortie.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def etat_installation(r):
    manque = emb.verifier_installation(r)
    manifeste = None
    try:
        with open(os.path.join(r.dossier_modele, "manifeste.json")) as f:
            manifeste = json.load(f)
    except (OSError, ValueError):
        pass
    return {"installe": not manque, "manque": manque, "venv": r.venv, "dossier_modele": r.dossier_modele,
            "versions": versions_venv(r) if os.path.exists(r.python) else None,
            "taille_venv_mo": round(taille_dossier(r.venv) / 1e6, 1) if os.path.isdir(r.venv) else 0,
            "taille_modele_mo": round(taille_dossier(r.dossier_modele) / 1e6, 1) if os.path.isdir(r.dossier_modele) else 0,
            "sha256": (manifeste or {}).get("sha256"), "modele": r.modele}


def telecharger(url, dest, attendu, journal):
    """Téléchargement avec reprise (Range) ; somme vérifiée ; le fichier final n'apparaît que s'il est correct."""
    if os.path.exists(dest) and somme_fichier(dest) == attendu:
        return False
    part = dest + ".part"
    for essai in range(4):
        deja = os.path.getsize(part) if os.path.exists(part) else 0
        req = urllib.request.Request(url, headers={"Range": "bytes=%d-" % deja} if deja else {})
        try:
            with urllib.request.urlopen(req, timeout=60) as rep:
                mode = "ab" if deja and rep.status == 206 else "wb"
                with open(part, mode) as f:
                    while True:
                        bloc = rep.read(1 << 20)
                        if not bloc:
                            break
                        f.write(bloc)
            break
        except OSError as e:
            journal("téléchargement interrompu (%s), reprise %d/3" % (type(e).__name__, essai + 1))
            time.sleep(2)
    else:
        raise RuntimeError("téléchargement impossible : %s" % url)
    if somme_fichier(part) != attendu:
        os.remove(part)
        raise RuntimeError("somme sha256 incorrecte pour %s (fichier supprimé)" % os.path.basename(dest))
    os.replace(part, dest)
    return True


def test_de_fumee(r):
    """Embarque deux phrases FR / EN équivalentes et une sans rapport ; la similarité doit les ordonner."""
    phrases = ["La migration du cluster Kubernetes est prévue en novembre.",
               "The Kubernetes cluster migration is planned for November.",
               "Ma sœur prépare le repas de famille de dimanche."]
    with emb.Moteur(r) as m:
        a, b, c = m.embarquer(phrases, "document")
    ab, ac = rch.produit_scalaire(a, b), rch.produit_scalaire(a, c)
    return {"fr_en": round(ab, 3), "fr_sans_rapport": round(ac, 3), "ok": ab > ac and len(a) > 0, "dim": len(a)}


def installer(r, a_sec=False, forcer=False, executeur=subprocess.run):
    emb.exiger_systeme_pris_en_charge(getattr(r, "systeme", None))      # refus clair sous Windows
    if r.modele not in SOMMES:
        raise RuntimeError("modèle inconnu : %s (connus : %s)" % (r.modele, ", ".join(SOMMES)))
    avant = etat_installation(r)
    plan = []
    if forcer or not os.path.exists(r.python):
        plan.append("créer le venv %s et installer %s" % (r.venv, REQUIREMENTS))
    if forcer or any(not os.path.exists(os.path.join(r.dossier_modele, f)) for f in FICHIERS_DISTANTS):
        plan.append("télécharger %s (%s)" % (r.modele, rch.MODELES[r.modele]["depot"]))
    plan.append("test de fumée (deux phrases FR / EN)")
    if a_sec:
        return {"a_sec": True, "deja_installe": avant["installe"], "plan": plan, "etat": avant}
    journal_ = []
    debut = time.monotonic()
    if forcer or not os.path.exists(r.python):
        t = time.monotonic()
        if forcer and os.path.isdir(r.venv):
            import shutil
            shutil.rmtree(r.venv)
        os.makedirs(os.path.dirname(r.venv) or ".", exist_ok=True)
        executeur([sys.executable, "-m", "venv", r.venv], check=True)
        executeur(["nice", "-n", "15", r.python, "-m", "pip", "install", "-q", "--disable-pip-version-check", "-r", REQUIREMENTS],
                  check=True)
        journal_.append("venv + paquets : %.0f s" % (time.monotonic() - t))
    os.makedirs(r.dossier_modele, exist_ok=True)
    sommes = SOMMES[r.modele]
    for local, distant in FICHIERS_DISTANTS.items():
        t = time.monotonic()
        if telecharger(URL % (rch.MODELES[r.modele]["depot"], distant), os.path.join(r.dossier_modele, local),
                       sommes[local], journal_.append):
            journal_.append("%s téléchargé : %.0f s" % (local, time.monotonic() - t))
    with open(os.path.join(r.dossier_modele, "manifeste.json"), "w") as f:
        json.dump({"modele": r.modele, "depot": rch.MODELES[r.modele]["depot"], "sha256": sommes, "installe_le": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}, f, indent=1)
    fumee = test_de_fumee(r)
    return {"installe": fumee["ok"], "test_de_fumee": fumee, "duree_s": round(time.monotonic() - debut, 1),
            "journal": journal_, "etat": etat_installation(r)}
