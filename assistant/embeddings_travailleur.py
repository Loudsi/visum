"""Processus enfant ÉPHÉMÈRE des embeddings (lot N15). Exécuté avec le python du venv de la recherche :

    nice -n 15 <venv>/bin/python -I assistant/embeddings_travailleur.py --modele DOSSIER [--threads 2]

N'importe RIEN du reste d'`assistant` (ni la base, ni la configuration) : seulement la bibliothèque standard, `numpy`,
`onnxruntime` et `tokenizers` (le venv). Protocole en JSON lignes :
  - sortie, première ligne : {"pret": true, "dim": N} (ou {"erreur": "..."} puis sortie 3) ;
  - entrée, une ligne par lot : {"textes": ["...", ...]} (préfixes de tâche déjà posés par l'appelant) ;
  - sortie, une ligne par lot : {"vecteurs": [[...], ...]} (pooling moyen masqué + normalisation L2).
Fin de l'entrée : le processus se termine. Rien n'est écrit sur le disque, aucun port n'est ouvert.
"""
import argparse
import json
import os
import sys

MAX_TOKENS = 512


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--modele", required=True)
    ap.add_argument("--threads", type=int, default=2)
    ns = ap.parse_args(argv)
    os.environ.setdefault("OMP_NUM_THREADS", str(ns.threads))
    os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
    try:
        import numpy as np
        import onnxruntime as ort
        from tokenizers import Tokenizer
        tok = Tokenizer.from_file(os.path.join(ns.modele, "tokenizer.json"))
        tok.enable_truncation(max_length=MAX_TOKENS)
        tok.enable_padding()
        so = ort.SessionOptions()
        so.intra_op_num_threads = ns.threads
        so.inter_op_num_threads = 1
        so.log_severity_level = 3
        session = ort.InferenceSession(os.path.join(ns.modele, "model_quantized.onnx"), so,
                                       providers=["CPUExecutionProvider"])
        noms = {i.name for i in session.get_inputs()}
        dim = session.get_outputs()[0].shape[-1]
    except Exception as e:                                   # noqa: BLE001 : tout échec d'installation est rendu à l'appelant
        print(json.dumps({"erreur": "%s: %s" % (type(e).__name__, str(e)[:300])}), flush=True)
        return 3
    print(json.dumps({"pret": True, "dim": int(dim) if isinstance(dim, int) else None}), flush=True)
    for ligne in sys.stdin:
        ligne = ligne.strip()
        if not ligne:
            continue
        textes = json.loads(ligne)["textes"]
        enc = tok.encode_batch(textes)
        ids = np.array([e.ids for e in enc], dtype=np.int64)
        masque = np.array([e.attention_mask for e in enc], dtype=np.int64)
        entrees = {"input_ids": ids, "attention_mask": masque}
        if "token_type_ids" in noms:
            entrees["token_type_ids"] = np.zeros_like(ids)
        sortie = session.run(None, entrees)[0]
        m = masque[:, :, None].astype(np.float32)
        poolee = (sortie * m).sum(axis=1) / np.maximum(m.sum(axis=1), 1e-9)
        poolee = poolee / np.maximum(np.linalg.norm(poolee, axis=1, keepdims=True), 1e-12)
        print(json.dumps({"vecteurs": np.round(poolee, 6).tolist()}), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
