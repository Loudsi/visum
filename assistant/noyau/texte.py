"""Texte partagé entre le cœur et les connecteurs (sorti de `connecteurs/m365/analyse.py`) : Markdown simple
vers HTML (messages et mails), marque des blocs d'agenda posés par l'assistant, vocabulaire « montré comme » d'un
événement. Pur : ni réseau, ni base, rien de propre à un fournisseur.
"""
import html as _html
import re

MARQUE_BLOC = "[Bloc assistant]"
MONTRE_COMME = ("free", "tentative", "busy", "oof", "workingElsewhere")

_SCHEMAS_LIEN = ("http://", "https://", "mailto:")
_RE_LIEN = re.compile(r"\[([^\]\n]+)\]\(([^)\s]+)\)")
_RE_GRAS = re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*")
_RE_ITALIQUE = re.compile(r"(?<![\*\w])\*(?=[^\s\*])(.+?)(?<=[^\s\*])\*(?![\*\w])")


def _inline(ligne):
    """Une ligne de Markdown simple -> HTML : TOUT est échappé d'abord ; gras `**`, italique `*`, liens `[t](u)` dont le schéma
    est http, https ou mailto (un autre schéma, `javascript:` compris, n'est jamais un lien : le texte reste du texte)."""
    brut = ligne.replace("\x00", "")
    liens = []

    def garder(m):
        texte, url = m.group(1), m.group(2)
        if not url.lower().startswith(_SCHEMAS_LIEN):
            return m.group(0)
        liens.append((texte, url))
        return "\x00%d\x00" % (len(liens) - 1)
    brut = _RE_LIEN.sub(garder, brut)
    h = _html.escape(brut, quote=True)
    h = _RE_GRAS.sub(r"<strong>\1</strong>", h)
    h = _RE_ITALIQUE.sub(r"<em>\1</em>", h)
    for i, (texte, url) in enumerate(liens):
        t = _RE_ITALIQUE.sub(r"<em>\1</em>", _RE_GRAS.sub(r"<strong>\1</strong>", _html.escape(texte, quote=True)))
        h = h.replace("\x00%d\x00" % i, '<a href="%s">%s</a>' % (_html.escape(url, quote=True), t))
    return h


def markdown_vers_html(texte, marque=None):
    """Markdown SIMPLE -> HTML de mail, échappé : paragraphes (lignes vides), retours à la ligne `<br>`, listes `- `, gras `**`,
    italique `*`, liens `[t](u)`. Aucun HTML libre ne passe (`<script>` devient du texte). `marque` : ligne en gras en tête
    (matrice `marquee`). Rend un HTML sans enveloppe `<html>`."""
    blocs, para, liste = [], [], []

    def fin_para():
        if para:
            blocs.append("<p>%s</p>" % "<br>".join(_inline(x) for x in para))
            para.clear()

    def fin_liste():
        if liste:
            blocs.append("<ul>%s</ul>" % "".join("<li>%s</li>" % _inline(x) for x in liste))
            liste.clear()
    for ligne in (texte or "").replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if not ligne.strip():
            fin_para()
            fin_liste()
        elif ligne.startswith("- "):
            fin_para()
            liste.append(ligne[2:].strip())
        else:
            fin_liste()
            para.append(ligne.rstrip())
    fin_para()
    fin_liste()
    if marque:
        blocs.insert(0, "<p><strong>%s</strong></p>" % _html.escape(marque))
    return "".join(blocs)


_RE_TITRE = re.compile(r"(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$")
_RE_FILET = re.compile(r"[ \t]{0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$")
_RE_PUCE = re.compile(r"( *)- (.*)$")
_RE_SEPARATION = re.compile(r"[ \t]*\|?[ \t]*:?-{3,}:?[ \t]*(\|[ \t]*:?-{3,}:?[ \t]*)*\|?[ \t]*$")


def _cellules(ligne):
    """Cellules d'une ligne de tableau Markdown (`| a | b |`) ; `\\|` reste un trait vertical dans la cellule."""
    t = ligne.strip().replace("\\|", "\x01")
    if t.startswith("|"):
        t = t[1:]
    if t.endswith("|"):
        t = t[:-1]
    return [c.strip().replace("\x01", "|") for c in t.split("|")]


def _tableau_html(entete, lignes):
    n = len(entete)

    def rangee(cells, balise):
        cells = (cells + [""] * n)[:n]
        return "<tr>%s</tr>" % "".join("<%s>%s</%s>" % (balise, _inline(c), balise) for c in cells)
    return "<table>%s%s</table>" % (rangee(entete, "th"), "".join(rangee(c, "td") for c in lignes))


def _liste_html(items):
    """Liste à puces, imbriquée selon l'indentation (2 espaces par niveau ; jamais plus d'un niveau de plus d'un coup)."""
    sortie, pile = [], 0
    for prof, texte in items:
        prof = min(prof, pile)
        while pile > prof + 1:
            sortie.append("</li></ul>")
            pile -= 1
        if pile == prof + 1:
            sortie.append("</li><li>" + _inline(texte))
        else:
            sortie.append("<ul><li>" + _inline(texte))
            pile += 1
    sortie.append("</li></ul>" * pile)
    return "".join(sortie)


def _elements(lignes):
    """Lignes -> éléments : ("li", (profondeur, texte)), ("bloc", html) (titre, filet, tableau, citation), ("vide", ""),
    ("txt", ligne)."""
    elements, i = [], 0
    while i < len(lignes):
        l = lignes[i]
        m = _RE_PUCE.match(l)
        if m:
            elements.append(("li", (len(m.group(1)) // 2, m.group(2))))
        elif not l.strip():
            elements.append(("vide", ""))
        elif l.startswith(">"):
            bloc = []
            while i < len(lignes) and lignes[i].startswith(">"):
                bloc.append(re.sub(r"^> ?", "", lignes[i]))
                i += 1
            elements.append(("bloc", "<blockquote>%s</blockquote>" % texte_vers_html("\n".join(bloc))))
            continue
        elif l.lstrip().startswith("|") and i + 1 < len(lignes) and _RE_SEPARATION.match(lignes[i + 1]) \
                and "|" in lignes[i + 1]:
            entete, corps = _cellules(l), []
            i += 2
            while i < len(lignes) and lignes[i].lstrip().startswith("|"):
                corps.append(_cellules(lignes[i]))
                i += 1
            elements.append(("bloc", _tableau_html(entete, corps)))
            continue
        elif _RE_TITRE.match(l):
            m = _RE_TITRE.match(l)
            niveau = min(len(m.group(1)), 3)
            elements.append(("bloc", "<h%d>%s</h%d>" % (niveau, _inline(m.group(2)), niveau)))
        elif _RE_FILET.match(l):
            elements.append(("bloc", "<hr>"))
        else:
            elements.append(("txt", l))
        i += 1
    return elements


def texte_vers_html(texte):
    """Markdown -> HTML pour Teams (le type « text » colle tout sur une ligne : constat du 15/10). Même Markdown simple que les
    mails (`markdown_vers_html`) : **gras**, *italique*, [liens](http…), listes `- `, un retour à la ligne par ligne
    (`<br>`) et une ligne vide = un `<br>`, ce que Teams rend.  (messages longs mis en forme) : titres `#`, `##`, `###`
    (`<h1>`..`<h3>`, au-delà `<h3>`), tableaux `| a | b |` suivis d'une ligne `|---|---|` (`<table>`, première ligne en
    `<th>`), citations `> ` (`<blockquote>`, leur contenu converti de même), filet `---` (`<hr>`), listes imbriquées (2 espaces
    par niveau). Les blocs (liste, titre, tableau, citation, filet) absorbent les lignes vides qui les touchent, et la ligne
    juste avant un bloc n'a pas de `<br>`. Le texte est ÉCHAPPÉ : aucun HTML libre ne passe. Pas de liste numérotée ni de code
    (ils restent du texte)."""
    lignes = (texte or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    elements = _elements(lignes)
    gardes = []
    for i, (genre, valeur) in enumerate(elements):
        if genre == "vide":
            avant = elements[i - 1][0] if i > 0 else None
            apres = elements[i + 1][0] if i + 1 < len(elements) else None
            if avant in ("li", "bloc") or apres in ("li", "bloc"):
                continue
        gardes.append((genre, valeur))
    sortie, liste = [], []

    def fin():
        if liste:
            sortie.append(_liste_html(liste))
            liste.clear()
    for i, (genre, valeur) in enumerate(gardes):
        if genre == "li":
            liste.append(valeur)
            continue
        fin()
        suivant = gardes[i + 1][0] if i + 1 < len(gardes) else None
        if genre == "vide":
            sortie.append("<br>")
        elif genre == "bloc":
            sortie.append(valeur)
        else:
            sortie.append(_inline(valeur) + ("" if suivant in ("li", "bloc") else "<br>"))
    fin()
    return "".join(sortie)


def sujet_de_bloc(sujet):
    """Objet d'un bloc posé par l'assistant : toujours marqué `[Bloc assistant]` en tête, une seule fois."""
    s = (sujet or "").strip()
    if s.startswith(MARQUE_BLOC):
        s = s[len(MARQUE_BLOC):].strip()
    return ("%s %s" % (MARQUE_BLOC, s)).strip()


def est_bloc(sujet):
    return (sujet or "").lstrip().startswith(MARQUE_BLOC)
