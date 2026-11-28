"""Erreurs techniques de l'API (HTTP 500) : message SIMPLE pour l'utilisateur, détail COMPLET dans
les journaux, reliés par une référence.

Pour l'utilisateur (application mobile, logiciel web) — aucun détail interne (ni type d'erreur, ni
nom de table ou de contrainte) :
      {"error": "Problème technique sur le serveur. Vérifiez avec le support en donnant la
                 référence ERR-20261128-1A2B3C.",
       "reference": "ERR-20261128-1A2B3C"}

Dans les journaux du serveur, sous la MÊME référence : méthode, adresse, utilisateur, paramètres et
contenu de la requête (mots de passe et jetons masqués), type et message de l'erreur, traceback.

Retrouver une erreur signalée par un utilisateur :
    grep -A 60 "ERR-20261128-1A2B3C" /home/gestionstock/logs/erreurs-api.log
    (ou : sudo journalctl -u gestionstock | grep -A 60 "ERR-20261128-1A2B3C")

Couvre : les exceptions non gérées (vues DRF et vues Django sous /API/), et les réponses 500
construites par les vues elles-mêmes (ex. {"error": "Erreur inattendue: <détail interne>"}) :
leur contenu va au journal, l'utilisateur reçoit le message simple.

Avant : page HTML « Server Error (500) » sans aucun détail, ou détail interne montré à
l'utilisateur, et rien d'exploitable dans les journaux (aucune configuration de journalisation).
"""
import json
import logging
import uuid

from django.utils import timezone

logger = logging.getLogger('API.erreurs')

CHAMPS_SECRETS = ('password', 'mot_de_passe', 'motdepasse', 'token', 'secret', 'access', 'refresh')
LONGUEUR_MAX_CONTENU = 4000
ATTRIBUT_TRAITE = '_erreur_api_reference'   # réponse déjà traitée (référence déjà donnée)


def nouvelle_reference():
    return f"ERR-{timezone.localtime():%Y%m%d}-{uuid.uuid4().hex[:6].upper()}"


def message_utilisateur(reference):
    return (f"Problème technique sur le serveur. Vérifiez avec le support en donnant la "
            f"référence {reference}.")


def corps_reponse(reference):
    """Ce que voit l'utilisateur : aucun détail interne, seulement la référence."""
    return {'error': message_utilisateur(reference), 'reference': reference}


def _masquer(donnees):
    """Copie des données de la requête sans mots de passe ni jetons."""
    if isinstance(donnees, dict):
        return {k: ('***' if any(s in str(k).lower() for s in CHAMPS_SECRETS) else _masquer(v))
                for k, v in donnees.items()}
    if isinstance(donnees, (list, tuple)):
        return [_masquer(v) for v in donnees]
    return donnees


def _contenu_requete(request):
    try:
        donnees = getattr(request, 'data', None)          # requête DRF
        if donnees is None:
            donnees = request.POST.dict() if request.POST else None
        if hasattr(donnees, 'dict'):
            donnees = donnees.dict()
        texte = json.dumps(_masquer(donnees), ensure_ascii=False, default=str) if donnees else ''
    except Exception:                                      # contenu illisible : on n'empêche pas le journal
        texte = '(contenu illisible)'
    return texte[:LONGUEUR_MAX_CONTENU]


def _entete(request, reference):
    user = getattr(request, 'user', None)
    qui = (f"{user.username} (id {user.pk})" if getattr(user, 'is_authenticated', False) else 'anonyme')
    params = _masquer(request.GET.dict()) if hasattr(request, 'GET') else {}
    chemin = request.get_full_path() if hasattr(request, 'get_full_path') else ''
    return (f"{reference} | {request.method} {chemin} | utilisateur : {qui} | "
            f"paramètres : {json.dumps(params, ensure_ascii=False, default=str)} | "
            f"contenu : {_contenu_requete(request)}")


def journaliser(exc, request, reference):
    """Exception non gérée : détail complet (type, message, traceback) dans les journaux."""
    logger.error("%s | %s : %s", _entete(request, reference), type(exc).__name__, exc,
                 exc_info=(type(exc), exc, exc.__traceback__))


def journaliser_reponse(request, reference, status, contenu):
    """Réponse 500 construite par une vue : son contenu (souvent le détail de l'erreur) au journal."""
    if isinstance(contenu, bytes):
        contenu = contenu.decode('utf-8', 'replace')
    logger.error("%s | réponse HTTP %s de la vue : %s", _entete(request, reference), status,
                 str(contenu)[:LONGUEUR_MAX_CONTENU])


def gestionnaire_exceptions(exc, context):
    """EXCEPTION_HANDLER de DRF : erreurs prévues inchangées (400, 403, 404…) ; erreur non prévue
    → 500 avec message simple et référence, détail complet dans les journaux."""
    from rest_framework.response import Response
    from rest_framework.views import exception_handler, set_rollback

    reponse = exception_handler(exc, context)
    if reponse is not None:
        return reponse
    request = context.get('request')
    reference = nouvelle_reference()
    journaliser(exc, request, reference)
    set_rollback()   # comme DRF pour ses propres erreurs : la transaction en cours est annulée
    reponse = Response(corps_reponse(reference), status=500)
    setattr(reponse, ATTRIBUT_TRAITE, reference)
    return reponse


class ErreursApiMiddleware:
    """Pour toutes les adresses /API/ :
    - exception non gérée d'une vue Django classique (hors DRF) → message simple + référence ;
    - réponse 500 construite par une vue (ex. « Erreur inattendue: … ») → son contenu au journal,
      l'utilisateur reçoit le message simple + référence."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        reponse = self.get_response(request)
        if (request.path.startswith('/API/') and getattr(reponse, 'status_code', 200) >= 500
                and not getattr(reponse, ATTRIBUT_TRAITE, None)):
            from django.http import JsonResponse
            reference = nouvelle_reference()
            contenu = getattr(reponse, 'content', b'') if not getattr(reponse, 'streaming', False) else b'(flux)'
            journaliser_reponse(request, reference, reponse.status_code, contenu)
            reponse = JsonResponse(corps_reponse(reference), status=reponse.status_code,
                                   json_dumps_params={'ensure_ascii': False})
            setattr(reponse, ATTRIBUT_TRAITE, reference)
        return reponse

    def process_exception(self, request, exc):
        if not request.path.startswith('/API/'):
            return None   # pages web : comportement Django habituel
        from django.http import JsonResponse
        reference = nouvelle_reference()
        journaliser(exc, request, reference)
        reponse = JsonResponse(corps_reponse(reference), status=500, json_dumps_params={'ensure_ascii': False})
        setattr(reponse, ATTRIBUT_TRAITE, reference)
        return reponse
