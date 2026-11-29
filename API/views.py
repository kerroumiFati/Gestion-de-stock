import html as _html
import logging
from decimal import Decimal, InvalidOperation
from django.contrib.auth import authenticate
from django.shortcuts import render
from django.db import transaction, IntegrityError
from django.db.models import Sum, Q, F, Max, Prefetch
from django.db.models.deletion import ProtectedError
from rest_framework import viewsets, generics, status
from rest_framework import permissions
from rest_framework.permissions import IsAuthenticated, IsAdminUser, AllowAny
from rest_framework.decorators import api_view, action
from rest_framework.response import Response
from django.http import JsonResponse
from rest_framework.views import APIView
from rest_framework.permissions import IsAuthenticated, IsAdminUser

from .serializers import *  # noqa: F401
from .serializers import StockMoveSerializer, InventorySessionSerializer, InventoryLineSerializer
from .models import *
from django.shortcuts import get_object_or_404
from .audit import log_event
from .mixins import TenantFilterMixin, WarehouseRelatedTenantMixin

# Configure logging
logger = logging.getLogger(__name__)


def nb_cartons(quantite, upc):
    """Nombre de cartons d'une ligne (quantité en unités), le reste en fraction de carton :
    carton de 8 -> 1 u = « 1/8 », 8 u = « 1 », 10 u = « 1 + 2/8 » ; « - » si pas en carton."""
    if not upc or upc <= 1:
        return '-'
    q = abs(int(quantite or 0))
    ct, reste = divmod(q, upc)
    if not reste:
        return str(ct)
    return f'{ct} + {reste}/{upc}' if ct else f'{reste}/{upc}'


def _tournee_id_valide(valeur):
    """Id de TourneeMobile envoyé par le téléphone, ou None s'il est absent ou inconnu."""
    from API.distribution_models import TourneeMobile
    v = str(valeur or '').strip()
    if not v.isdigit():
        return None
    return int(v) if TourneeMobile.objects.filter(pk=int(v)).exists() else None


# ── Conversion nombre → lettres (français / dinars algériens) ───────────────

def _nombre_en_lettres(montant):
    """Retourne le montant en toutes lettres (Dinars et Centimes)."""
    UNITES = ['', 'Un', 'Deux', 'Trois', 'Quatre', 'Cinq', 'Six', 'Sept', 'Huit', 'Neuf',
              'Dix', 'Onze', 'Douze', 'Treize', 'Quatorze', 'Quinze', 'Seize',
              'Dix-Sept', 'Dix-Huit', 'Dix-Neuf']
    DIZAINES = ['', 'Dix', 'Vingt', 'Trente', 'Quarante', 'Cinquante',
                'Soixante', 'Soixante', 'Quatre-Vingt', 'Quatre-Vingt']

    def _inf100(n):
        if n == 0:
            return ''
        if n < 20:
            return UNITES[n]
        d, u = divmod(n, 10)
        if d == 7:
            return ('Soixante-et-Onze' if u == 1
                    else 'Soixante-' + UNITES[10 + u] if u else 'Soixante-Dix')
        if d == 8:
            return 'Quatre-Vingts' if u == 0 else 'Quatre-Vingt-' + UNITES[u]
        if d == 9:
            return 'Quatre-Vingt-' + UNITES[10 + u]
        sep = '-et-' if u == 1 else '-'
        return DIZAINES[d] + (sep + UNITES[u] if u else '')

    def _inf1000(n):
        if n == 0:
            return ''
        parts = []
        c, reste = divmod(n, 100)
        if c == 1:
            parts.append('Cent' if reste else 'Cent')
        elif c > 1:
            parts.append(UNITES[c] + (' Cents' if reste == 0 else ' Cent'))
        if reste:
            parts.append(_inf100(reste))
        return ' '.join(p for p in parts if p)

    def _entier(n):
        if n == 0:
            return 'Zéro'
        parts = []
        milliards, n = divmod(n, 1_000_000_000)
        if milliards == 1:
            parts.append('Un Milliard')
        elif milliards > 1:
            parts.append(_inf1000(milliards) + ' Milliards')
        millions, n = divmod(n, 1_000_000)
        if millions == 1:
            parts.append('Un Million')
        elif millions > 1:
            parts.append(_inf1000(millions) + ' Millions')
        milliers, n = divmod(n, 1_000)
        if milliers == 1:
            parts.append('Mille')
        elif milliers > 1:
            parts.append(_inf1000(milliers) + ' Mille')
        if n:
            parts.append(_inf1000(n))
        return ' '.join(p for p in parts if p)

    montant = Decimal(str(montant))
    entier = int(montant)
    centimes = int(round((montant - entier) * 100))
    result = _entier(entier) + ' Dinars'
    if centimes:
        result += ' et ' + (_inf100(centimes) or 'Zéro') + ' Centimes'
    return result

# Simple raw endpoint to fetch categories directly from DB for diagnostics
from rest_framework.decorators import api_view, permission_classes
@api_view(['GET'])
@permission_classes([permissions.IsAuthenticated])
def categories_raw(request):
    """Retourne les catégories de l'entreprise de l'utilisateur connecté"""
    try:
        # Filtrer par company de l'utilisateur OU données sans company (null)
        if hasattr(request, 'company') and request.company is not None:
            categories = Categorie.objects.filter(Q(company=request.company) | Q(company__isnull=True))
        else:
            # Si l'utilisateur n'a pas de company, afficher les données sans company
            categories = Categorie.objects.filter(company__isnull=True)

        rows = []
        for cat in categories:
            rows.append({
                'id': cat.id,
                'nom': cat.nom,
                'description': cat.description,
                'parent': cat.parent_id,
                'couleur': cat.couleur,
                'icone': cat.icone,
                'is_active': cat.is_active,
                'products_count': cat.get_products_count()  # Calculer le nombre de produits
            })
        return Response(rows)
    except Exception as e:
        logger.exception('categories_raw failed: %s', e)
        return Response({'error': str(e)}, status=500)

# API pour les Catégories
class CategorieViewSet(TenantFilterMixin, viewsets.ModelViewSet):
    queryset = Categorie.objects.all().order_by('nom')
    serializer_class = CategorieSerializer
    pagination_class = None  # Désactiver la pagination pour simplifier le front
    permission_classes = [IsAuthenticated]

    def list(self, request, *args, **kwargs):
        try:
            logger.info('GET /API/categories/ called from %s', request.META.get('REMOTE_ADDR'))
            print('[API] /API/categories/ called from', request.META.get('REMOTE_ADDR'))
            qs = self.filter_queryset(self.get_queryset())
            count = qs.count()
            logger.info('Categories queryset count = %s', count, qs)
            print('[API] Categories queryset count =', count)
            serializer = self.get_serializer(qs, many=True)
            data = serializer.data
            # Log a compact preview of what we send to the front
            preview = data[:3] if isinstance(data, list) else data
            logger.info('Categories response preview (first 3): %s', preview)
            try:
                simple_preview = [ {'id': c.get('id'), 'nom': c.get('nom'), 'is_active': c.get('is_active')} for c in (data[:3] if isinstance(data, list) else []) ]
            except Exception:
                simple_preview = preview
            print('[API] Categories response preview (first 3 simplified):', simple_preview)
            print('[API] Categories total returned:', len(data) if isinstance(data, list) else 'non-list')
            return Response(data)
        except Exception as e:
            logger.exception('Error in categories list: %s', e)
            return Response({'error': str(e)}, status=500)
    
    def get_serializer_class(self):
        if self.action == 'tree':
            return CategorieTreeSerializer
        return CategorieSerializer
    
    @action(detail=False)
    def tree(self, request):
        """Retourne la hiérarchie complète des catégories sous forme d'arbre (filtrée par entreprise)"""
        # Utiliser get_queryset() pour avoir le filtrage automatique par entreprise
        base_qs = self.get_queryset()
        root_categories = base_qs.filter(parent=None, is_active=True).order_by('nom')
        serializer = CategorieTreeSerializer(root_categories, many=True)
        return Response(serializer.data)
    
    @action(detail=False)
    def roots(self, request):
        """Retourne uniquement les catégories racines (sans parent, filtrées par entreprise)"""
        # Utiliser get_queryset() pour avoir le filtrage automatique par entreprise
        base_qs = self.get_queryset()
        root_categories = base_qs.filter(parent=None, is_active=True).order_by('nom')
        serializer = self.get_serializer(root_categories, many=True)
        return Response(serializer.data)
    
    @action(detail=True)
    def children(self, request, pk=None):
        """Retourne les sous-catégories directes d'une catégorie"""
        categorie = self.get_object()
        children = categorie.sous_categories.filter(is_active=True).order_by('nom')
        serializer = self.get_serializer(children, many=True)
        return Response(serializer.data)
    
    @action(detail=True)
    def products(self, request, pk=None):
        """Retourne les produits d'une catégorie (sans les sous-catégories)"""
        categorie = self.get_object()
        products = categorie.produits.filter(is_active=True).order_by('reference')
        serializer = ProduitSerializer(products, many=True)
        return Response(serializer.data)
    
    @action(detail=True)
    def all_products(self, request, pk=None):
        """Retourne tous les produits d'une catégorie et de ses sous-catégories"""
        categorie = self.get_object()
        # Récupérer tous les IDs des catégories et sous-catégories
        category_ids = [categorie.id]
        for child in categorie.get_all_children():
            category_ids.append(child.id)
        
        products = Produit.objects.filter(
            categorie_id__in=category_ids, 
            is_active=True
        ).order_by('reference')
        serializer = ProduitSerializer(products, many=True)
        return Response(serializer.data)
    
    @action(detail=False)
    def stats(self, request):
        """Statistiques des catégories (filtrées par entreprise)"""
        # Utiliser get_queryset() pour avoir le filtrage automatique par entreprise
        base_qs = self.get_queryset()
        stats = {
            'total_categories': base_qs.filter(is_active=True).count(),
            'categories_racines': base_qs.filter(parent=None, is_active=True).count(),
            'categories_avec_produits': base_qs.filter(
                produits__is_active=True, is_active=True
            ).distinct().count(),
        }
        return Response(stats)

    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        try:
            return super().destroy(request, *args, **kwargs)
        except ProtectedError:
            nb_produits = instance.produits.count()
            return Response(
                {'error': f"Impossible de supprimer cette catégorie : {nb_produits} produit(s) y sont encore rattaché(s). "
                          f"Déplacez ou supprimez d'abord ces produits."},
                status=status.HTTP_409_CONFLICT
            )

class ClientViewSet(TenantFilterMixin, viewsets.ModelViewSet):
    queryset = Client.objects.all().order_by('nom')
    serializer_class = ClientSerializer
    permission_classes = [IsAuthenticated]

    def create(self, request, *args, **kwargs):
        """Création idempotente sur l'uuid envoyé par le téléphone.

        Client créé hors connexion, envoi dont la réponse se perd (délai dépassé alors que le
        serveur l'a déjà créé) : le téléphone renvoie le même uuid. Avant : 400 « un client avec
        cet UUID existe déjà » à chaque nouvel essai, pour toujours, et les ventes de ce client
        restaient bloquées sur le téléphone. Maintenant : le client déjà créé est renvoyé (200)."""
        uuid_envoye = str(request.data.get('uuid') or '').strip()
        if uuid_envoye:
            # Recherche sans le filtre d'entreprise : l'uuid est aléatoire et généré par le téléphone
            # qui a créé le client (seul lui le connaît) ; un livreur sans profil d'entreprise ne
            # « verrait » pas le client rattaché à l'entreprise de son van.
            existant = Client.objects.filter(uuid=uuid_envoye).first() if self._uuid_valide(uuid_envoye) else None
            if existant is not None:
                return Response(self.get_serializer(existant).data, status=status.HTTP_200_OK)
        return super().create(request, *args, **kwargs)

    @staticmethod
    def _uuid_valide(valeur):
        import uuid as _uuid
        try:
            _uuid.UUID(valeur)
            return True
        except (ValueError, AttributeError, TypeError):
            return False

    def perform_create(self, serializer):
        """
        Assigner automatiquement la company de l'utilisateur connecté lors de la création
        Si le client est créé depuis l'app mobile (par un livreur):
        1. Créer un arrêt dans la tournée active du livreur
        2. Créer une configuration hebdomadaire pour le jour actuel
        """
        # Déterminer la company à assigner
        company_to_assign = None

        # Priorité 1: Company du request (middleware)
        if hasattr(self.request, 'company') and self.request.company is not None:
            company_to_assign = self.request.company
            print(f"[CLIENT_CREATE] Company depuis request: {company_to_assign}")
        else:
            # Priorité 2: Si créé par un livreur, utiliser la company du livreur
            try:
                from .distribution_models import LivreurDistribution
                livreur = LivreurDistribution.objects.filter(user=self.request.user).first()
                if livreur:
                    # Essayer d'obtenir company depuis le profil utilisateur
                    if hasattr(livreur.user, 'profile') and livreur.user.profile.company:
                        company_to_assign = livreur.user.profile.company
                        print(f"[CLIENT_CREATE] Company depuis user.profile: {company_to_assign}")
                    # Sinon essayer depuis l'entrepôt
                    elif livreur.entrepot and livreur.entrepot.company:
                        company_to_assign = livreur.entrepot.company
                        print(f"[CLIENT_CREATE] Company depuis entrepôt: {company_to_assign}")
                    else:
                        print(f"[CLIENT_CREATE] ⚠️ Livreur trouvé mais pas de company accessible")
            except Exception as e:
                print(f"[CLIENT_CREATE] Erreur détection company livreur: {e}")
                import traceback
                traceback.print_exc()

        # Sauvegarder avec la company appropriée
        if company_to_assign:
            obj = serializer.save(company=company_to_assign)
            print(f"[CLIENT_CREATE] ✅ Client créé avec company: {company_to_assign}")
        else:
            obj = serializer.save()
            print(f"[CLIENT_CREATE] ⚠️ Client créé SANS company!")

        try:
            log_event(self.request, 'client.create', target=obj, metadata={'id': obj.id, 'nom': obj.nom})
        except Exception:
            pass

        # Vérifier si la requête vient d'un livreur (app mobile)
        try:
            from .distribution_models import LivreurDistribution, TourneeMobile, ArretTourneeMobile, ClientLivreurHebdo
            from datetime import datetime, date

            print(f"\n{'='*60}")
            print(f"[CLIENT_CREATE] Début du processus de création")
            print(f"[CLIENT_CREATE] Utilisateur: {self.request.user.username} (ID: {self.request.user.id})")
            print(f"[CLIENT_CREATE] Client: {obj.nom} {obj.prenom} (ID: {obj.id})")
            print(f"[CLIENT_CREATE] Company: {obj.company}")
            print(f"{'='*60}\n")

            # Essayer de récupérer le livreur associé à l'utilisateur
            livreur = LivreurDistribution.objects.filter(user=self.request.user).first()

            if not livreur:
                print(f"[CLIENT_CREATE] ❌ Aucun livreur trouvé pour l'utilisateur {self.request.user.username}")
                print(f"[CLIENT_CREATE] Le client a été créé mais sans configuration automatique")
                return

            if livreur:
                today = date.today()
                jour_semaine = today.isoweekday()  # 1=Lundi, 7=Dimanche

                print(f"[CLIENT_CREATE] Client créé par livreur {livreur.nom} (Matricule: {livreur.matricule})")
                print(f"[CLIENT_CREATE] Client: {obj.nom} {obj.prenom} (ID: {obj.id})")
                print(f"[CLIENT_CREATE] Jour: {jour_semaine} ({['', 'Lundi', 'Mardi', 'Mercredi', 'Jeudi', 'Vendredi', 'Samedi', 'Dimanche'][jour_semaine]})")

                # 1. Chercher la tournée active du livreur
                # Priorité 1: Tournée EN COURS (peu importe la date)
                tournee_active = TourneeMobile.objects.filter(
                    livreur=livreur,
                    statut='en_cours'
                ).first()

                # Priorité 2: Si pas de tournée en cours, chercher une tournée planifiée pour aujourd'hui
                if not tournee_active:
                    tournee_active = TourneeMobile.objects.filter(
                        livreur=livreur,
                        date_tournee=today,
                        statut='planifiee'
                    ).first()

                if tournee_active:
                    print(f"[CLIENT_CREATE] ✅ Tournée trouvée: {tournee_active.id} (Statut: {tournee_active.statut}, Date: {tournee_active.date_tournee})")

                    # Calculer le prochain ordre de passage
                    dernier_ordre = ArretTourneeMobile.objects.filter(
                        tournee=tournee_active
                    ).aggregate(Max('ordre_passage'))['ordre_passage__max'] or 0

                    nouvel_ordre = dernier_ordre + 1

                    # Créer l'arrêt dans la tournée
                    arret = ArretTourneeMobile.objects.create(
                        tournee=tournee_active,
                        client=obj,
                        ordre_passage=nouvel_ordre,
                        statut='en_attente',
                        latitude=obj.lat,
                        longitude=obj.lng
                    )
                    print(f"[CLIENT_CREATE] Arrêt créé avec ordre {nouvel_ordre}")
                else:
                    print(f"[CLIENT_CREATE] Aucune tournée active trouvée pour {livreur.nom}")

                # 2. Créer la configuration hebdomadaire pour le jour actuel
                print(f"\n[CLIENT_CREATE] --- Création configuration hebdomadaire ---")
                print(f"[CLIENT_CREATE] Client: {obj.id} ({obj.nom} {obj.prenom})")
                print(f"[CLIENT_CREATE] Livreur: {livreur.id} ({livreur.nom})")
                print(f"[CLIENT_CREATE] Jour: {jour_semaine} ({['', 'Lundi', 'Mardi', 'Mercredi', 'Jeudi', 'Vendredi', 'Samedi', 'Dimanche'][jour_semaine]})")
                print(f"[CLIENT_CREATE] Company: {obj.company}")

                # VÉRIFICATION CRITIQUE: Le client doit avoir une company
                if not obj.company:
                    print(f"[CLIENT_CREATE] ❌ ERREUR: Client sans company! Impossible de créer la configuration.")
                    print(f"[CLIENT_CREATE] ❌ Configuration hebdomadaire NON créée")
                    return

                # Vérifier que la configuration n'existe pas déjà
                # NOTE: La contrainte unique est sur (client, jour_semaine, company)
                # Un client ne peut être configuré qu'une seule fois par jour dans la même company
                config_exists = ClientLivreurHebdo.objects.filter(
                    client=obj,
                    jour_semaine=jour_semaine,
                    company=obj.company
                ).exists()

                print(f"[CLIENT_CREATE] Configuration existe déjà? {config_exists}")

                if not config_exists:
                    try:
                        config = ClientLivreurHebdo.objects.create(
                            company=obj.company,
                            client=obj,
                            livreur=livreur,
                            jour_semaine=jour_semaine,
                            ordre_passage=None,  # Sera défini manuellement si nécessaire
                            is_active=True
                        )
                        print(f"[CLIENT_CREATE] ✅ Configuration hebdomadaire créée (ID: {config.id})")
                        print(f"[CLIENT_CREATE] ✅ Jour: {['', 'Lundi', 'Mardi', 'Mercredi', 'Jeudi', 'Vendredi', 'Samedi', 'Dimanche'][jour_semaine]}")
                    except Exception as e:
                        print(f"[CLIENT_CREATE] ❌ Erreur création config: {e}")
                        import traceback
                        traceback.print_exc()
                else:
                    print(f"[CLIENT_CREATE] ⚠️ Configuration hebdomadaire existe déjà pour ce client/jour/company")

                # 3. Ajouter le client à la liste clients_assignes du livreur
                # pour qu'il soit retourné par l'endpoint clients_assignes
                if not livreur.clients_assignes.filter(id=obj.id).exists():
                    livreur.clients_assignes.add(obj)
                    print(f"[CLIENT_CREATE] Client ajouté à clients_assignes du livreur")

        except Exception as e:
            # Ne pas bloquer la création du client en cas d'erreur
            print(f"\n{'='*60}")
            print(f"[CLIENT_CREATE] ❌ ERREUR GLOBALE lors de la création de l'arrêt/config")
            print(f"[CLIENT_CREATE] Erreur: {e}")
            print(f"[CLIENT_CREATE] Type: {type(e).__name__}")
            print(f"{'='*60}\n")
            import traceback
            traceback.print_exc()
            print(f"{'='*60}\n")

    def perform_update(self, serializer):
        obj = serializer.save()
        try:
            log_event(self.request, 'client.update', target=obj, metadata={'id': obj.id, 'nom': obj.nom})
        except Exception:
            pass

    MSG_CLIENT_NON_SUPPRIMABLE = (
        "Ce client a des ventes / commandes (ou des bons et factures) : il ne peut pas être "
        "supprimé, car son historique doit être conservé. Pour corriger : gardez sa fiche ; "
        "si vous ne travaillez plus avec lui, modifiez son nom (par exemple « ANCIEN - … ») "
        "pour le repérer facilement."
    )

    def destroy(self, request, *args, **kwargs):
        """Client avec des ventes / commandes (liens protégés) : 400 avec un message clair
        au lieu d'une erreur 500 (ProtectedError)."""
        from django.db.models import ProtectedError, RestrictedError
        try:
            with transaction.atomic():
                return super().destroy(request, *args, **kwargs)
        except (ProtectedError, RestrictedError):
            return Response({'detail': self.MSG_CLIENT_NON_SUPPRIMABLE, 'code': 'client_avec_historique'},
                            status=status.HTTP_400_BAD_REQUEST)

    def perform_destroy(self, instance):
        mid = instance.id
        nom = instance.nom
        super().perform_destroy(instance)
        try:
            log_event(self.request, 'client.delete', target=None, metadata={'id': mid, 'nom': nom})
        except Exception:
            pass

    def get_queryset(self):
        """
        Override pour permettre l'accès aux clients pour les utilisateurs mobiles
        qui n'ont pas de company (livreurs)
        """
        # select_related : type de prix et secteur lus avec le client (avant : 1 requête par client)
        queryset = Client.objects.select_related('type_prix', 'secteur').order_by('nom')

        # Si l'utilisateur n'est pas authentifié, rien
        if not self.request.user.is_authenticated:
            return queryset.none()

        # Seul le superutilisateur voit les clients de toutes les entreprises
        if self.request.user.is_superuser:
            return queryset
        from .tenant import entreprise_de
        if getattr(self.request, 'company', None) is None:
            self.request.company = entreprise_de(self.request)   # téléphone (jeton JWT)

        # Si l'utilisateur a une company : ses clients + les clients sans entreprise
        # (créés sur les téléphones par des livreurs sans entreprise), comme TenantFilterMixin
        # et les listes de commandes. Avant, ces clients et leurs dettes étaient invisibles au bureau.
        if hasattr(self.request, 'company') and self.request.company is not None:
            from django.db.models import Q as _Q
            queryset = queryset.filter(_Q(company=self.request.company) | _Q(company__isnull=True))
        else:
            # Utilisateur mobile (livreur) - retourner les clients assignés + clients des tournées
            from .distribution_models import LivreurDistribution, TourneeMobile
            try:
                livreur = LivreurDistribution.objects.get(user=self.request.user)

                # Clients directement assignés au livreur
                clients_assignes_ids = livreur.clients_assignes.values_list('id', flat=True)

                # Clients des tournées actives (planifiée, en_cours) du livreur
                tournees_actives = TourneeMobile.objects.filter(
                    livreur=livreur,
                    statut__in=['planifiee', 'en_cours']
                )
                clients_tournees_ids = set()
                for tournee in tournees_actives:
                    clients_tournees_ids.update(
                        tournee.arrets.values_list('client_id', flat=True)
                    )

                # Clients du planning de la semaine (choisis un par un ou via les secteurs)
                from .distribution_prix_stock import jours_par_client
                clients_planning_ids = set(jours_par_client(livreur.id))

                # Combiner les listes
                all_client_ids = set(clients_assignes_ids) | clients_tournees_ids | clients_planning_ids
                queryset = Client.objects.filter(id__in=all_client_ids).order_by('nom')

            except LivreurDistribution.DoesNotExist:
                # Si pas de profil livreur, retourner aucun client
                return queryset.none()

        return queryset

    @action(detail=False, methods=['get'], permission_classes=[IsAuthenticated])
    def rapport_soldes(self, request):
        """
        Rapport consolidé des soldes clients.
        Retourne pour chaque client:
        - solde_initial : champ solde du modèle (positif = avance du client, négatif = dette)
        - reste_a_payer_ventes : restes à payer des ventes (web + mobile)
        - reste_a_payer_commandes : restes à payer des commandes livrées
        - dette_nette / solde_total : restes à payer - solde (positif = le client doit,
          négatif = le client a une avance)
        """
        from django.db.models import Sum, F, DecimalField
        from django.db.models.functions import Coalesce
        from decimal import Decimal

        # Récupérer tous les clients avec leur solde initial
        clients_qs = self.get_queryset().select_related('secteur', 'type_prix')

        rapport = []

        for client in clients_qs:
            # Solde initial du client (champ sur le modèle)
            solde_initial = float(client.solde) if client.solde is not None else 0.0

            # Calculer le reste à payer sur les ventes web
            ventes_web = Vente.objects.filter(client=client, statut='completed')
            reste_ventes_web = 0.0
            for vente in ventes_web:
                reste_ventes_web += float(vente.get_reste_a_payer())

            # Calculer le reste à payer sur les ventes mobiles. montant_paye inclut la monnaie
            # rendue : l'argent gardé est payé - rendu (avant : la monnaie rendue créait un
            # « reste » négatif qui effaçait d'autres dettes du client).
            from .distribution_models import VenteTourneeMobile, CommandeClient
            ventes_mobile = VenteTourneeMobile.objects.filter(client=client)
            reste_ventes_mobile = 0.0
            for vente_mobile in ventes_mobile:
                montant_total = float(vente_mobile.montant_total or 0)
                recu = float(vente_mobile.montant_paye or 0) - float(vente_mobile.montant_rendu or 0)
                reste_ventes_mobile += max(0.0, montant_total - recu)

            # Commandes livrées non (entièrement) payées (avant : ignorées)
            reste_commandes = 0.0
            for cmd in CommandeClient.objects.filter(client=client, statut='delivered'):
                reste_commandes += max(0.0, float(cmd.montant_total_ttc or 0) - float(cmd.montant_paye or 0))

            # Total reste à payer (ventes web + mobile)
            reste_a_payer_total = max(0, reste_ventes_web + reste_ventes_mobile)

            # Convention du modèle Client : solde POSITIF = avance (crédit) du client, NÉGATIF = dette.
            # Dette nette = restes à payer - solde (avant : solde + restes, une avance était
            # comptée comme une dette et un paiement faisait monter la « dette »).
            # solde_total / dette_nette : positif = le client doit, négatif = le client a une avance.
            dette_nette = reste_a_payer_total + reste_commandes - solde_initial
            solde_total = dette_nette

            # N'inclure que les clients avec un solde non nul ou un reste à payer
            if solde_initial != 0 or reste_a_payer_total > 0 or reste_commandes > 0:
                rapport.append({
                    'client_id': client.id,
                    'client_nom': client.nom,
                    'client_prenom': client.prenom,
                    'telephone': client.telephone or '',
                    'secteur': client.secteur.nom if client.secteur else None,
                    'solde_initial': round(solde_initial, 2),
                    'reste_a_payer_ventes': round(reste_a_payer_total, 2),
                    'reste_a_payer_commandes': round(reste_commandes, 2),
                    'avance': round(max(solde_initial, 0.0), 2),
                    'dette_nette': round(dette_nette, 2),
                    # Lecture simple : « Dette » (le client doit), « Avance » (le client a de
                    # l'argent d'avance) ou « À jour », avec le montant toujours positif
                    'situation': 'Dette' if dette_nette > 0.005 else ('Avance' if dette_nette < -0.005 else 'À jour'),
                    'montant_situation': round(abs(dette_nette), 2),
                    'libelle': (f"Dette : {dette_nette:,.2f} DA" if dette_nette > 0.005
                                else (f"Avance : {abs(dette_nette):,.2f} DA" if dette_nette < -0.005 else "À jour")).replace(',', ' '),
                    'solde_total': round(solde_total, 2),
                    'nombre_ventes_impayees': ventes_web.count() + ventes_mobile.count(),
                })

        # Trier par solde total décroissant
        rapport.sort(key=lambda x: x['solde_total'], reverse=True)

        return Response(rapport)

    @action(detail=True, methods=['post'], permission_classes=[IsAuthenticated])
    def payer_solde(self, request, pk=None):
        """
        Endpoint pour enregistrer un paiement de solde client
        Utilisé par l'app mobile pour augmenter le solde du client
        """
        from decimal import Decimal

        client = self.get_object()

        # Récupérer les données du paiement
        montant = request.data.get('montant')
        mode_paiement = request.data.get('mode_paiement') or 'especes'
        if mode_paiement == 'espece':
            mode_paiement = 'especes'
        notes = request.data.get('notes', '')
        date_paiement = request.data.get('date_paiement')

        # Un remboursement est de l'argent reçu : espèces ou chèque uniquement
        if mode_paiement not in ('especes', 'cheque'):
            return Response(
                {'error': f'Mode de paiement invalide : {mode_paiement} (espèces ou chèque)'},
                status=status.HTTP_400_BAD_REQUEST
            )

        # Valider le montant
        if not montant:
            return Response(
                {'error': 'Le montant est requis'},
                status=status.HTTP_400_BAD_REQUEST
            )

        try:
            montant_decimal = Decimal(str(montant))
            if montant_decimal <= 0:
                return Response(
                    {'error': 'Le montant doit être supérieur à zéro'},
                    status=status.HTTP_400_BAD_REQUEST
                )
        except (ValueError, InvalidOperation):
            return Response(
                {'error': 'Montant invalide'},
                status=status.HTTP_400_BAD_REQUEST
            )

        app_id = (request.data.get('app_id') or '').strip() or None

        def _deja_enregistre(p):
            return Response({
                'message': 'Paiement déjà enregistré',
                'deja_enregistre': True,
                'paiement_id': p.id,
                'client_id': p.client_id,
                'montant_paye': float(p.montant),
                'solde_avant': float(p.solde_avant),
                'solde_apres': float(p.solde_apres),
                'mode_paiement': p.mode_paiement,
                'date_paiement': p.date_paiement.isoformat(),
            }, status=status.HTTP_200_OK)

        # Renvoi de la même opération par l'app (retry après timeout) : ne pas recréditer.
        if app_id:
            existant = PaiementSolde.objects.filter(app_id=app_id).first()
            if existant:
                return _deja_enregistre(existant)

        company = getattr(request, 'company', None) or getattr(request.user, 'selected_company', None)
        try:
            with transaction.atomic():
                # Verrou sur le client : deux paiements simultanés ne doivent pas
                # s'écraser (lecture du solde puis écriture).
                client = Client.objects.select_for_update().get(pk=client.pk)
                solde_actuel = client.solde or Decimal('0')
                nouveau_solde = solde_actuel + montant_decimal
                client.solde = nouveau_solde
                client.save()

                # Enregistrer le paiement dans l'historique
                paiement = PaiementSolde.objects.create(
                    client=client,
                    company=company,
                    montant=montant_decimal,
                    mode_paiement=mode_paiement,
                    solde_avant=solde_actuel,
                    solde_apres=nouveau_solde,
                    notes=notes,
                    enregistre_par=request.user,
                    app_id=app_id,
                    tournee_id=_tournee_id_valide(request.data.get('tournee')),
                )
        except IntegrityError:
            existant = PaiementSolde.objects.filter(app_id=app_id).first() if app_id else None
            if existant:
                return _deja_enregistre(existant)
            raise

        # Log l'événement
        try:
            log_event(
                request,
                'client.paiement_solde',
                target=client,
                metadata={
                    'paiement_id': paiement.id,
                    'client_id': client.id,
                    'client_nom': f'{client.nom} {client.prenom}',
                    'montant': float(montant_decimal),
                    'mode_paiement': mode_paiement,
                    'solde_avant': float(solde_actuel),
                    'solde_apres': float(nouveau_solde),
                    'notes': notes,
                }
            )
        except Exception as e:
            print(f"Erreur lors du logging: {e}")

        return Response({
            'message': 'Paiement enregistré avec succès',
            'paiement_id': paiement.id,
            'client_id': client.id,
            'client_nom': f'{client.nom} {client.prenom}',
            'montant_paye': float(montant_decimal),
            'solde_avant': float(solde_actuel),
            'solde_apres': float(nouveau_solde),
            'mode_paiement': mode_paiement,
            'date_paiement': paiement.date_paiement.isoformat(),
        }, status=status.HTTP_200_OK)

    @action(detail=True, methods=['get'], permission_classes=[IsAuthenticated])
    def historique_paiements(self, request, pk=None):
        """
        Récupérer l'historique complet des paiements de solde d'un client
        """
        print(f"[HISTORIQUE] User: {request.user.username}, pk={pk}, Company: {getattr(request, 'company', None)}")

        try:
            client = self.get_object()
            print(f"[HISTORIQUE] Client trouvé: {client.nom} {client.prenom} (ID: {client.id})")
        except Exception as e:
            print(f"[HISTORIQUE] Erreur get_object: {e}")
            raise

        # Tous les paiements du client : paiements de solde (compte), paiements des ventes du
        # PC (PaiementVente), règlements des ventes du téléphone (EncaissementVente) et des
        # commandes (EncaissementCommande). Un encaissement « sur le compte » (PaiementClient)
        # est enregistré en parts sur ces documents : on liste les parts (pas de double compte).
        from .distribution_models import EncaissementVente, EncaissementCommande
        modes = {
            'especes': 'Espèces', 'cash': 'Espèces', 'cheque': 'Chèque', 'check': 'Chèque',
            'virement': 'Virement', 'transfer': 'Virement', 'carte': 'Carte bancaire',
            'card': 'Carte bancaire', 'credit': 'Crédit', 'avoir': 'Avoir', 'other': 'Autre',
        }

        def _user(u):
            return u.username if u else None

        result = []
        for p in PaiementSolde.objects.filter(client=client).select_related('enregistre_par'):
            result.append({
                'id': p.id, 'type': 'solde', 'type_display': 'Paiement sur le compte',
                'montant': float(p.montant),
                'mode_paiement': p.mode_paiement,
                'mode_paiement_display': p.get_mode_paiement_display(),
                'date_paiement': p.date_paiement.isoformat(),
                'bon': None,
                'solde_avant': float(p.solde_avant),
                'solde_apres': float(p.solde_apres),
                'notes': p.notes,
                'enregistre_par': _user(p.enregistre_par),
            })
        for p in PaiementVente.objects.filter(vente__client=client).select_related('vente', 'created_by'):
            result.append({
                'id': p.id, 'type': 'vente', 'type_display': 'Paiement de vente',
                'montant': float(p.montant),
                'mode_paiement': p.moyen_paiement,
                'mode_paiement_display': p.get_moyen_paiement_display(),
                'date_paiement': p.date_paiement.isoformat(),
                'bon': p.vente.numero,
                'solde_avant': None, 'solde_apres': None,
                'notes': p.notes or p.reference or '',
                'enregistre_par': _user(p.created_by),
            })
        for p in EncaissementVente.objects.filter(vente__client=client).select_related('vente', 'enregistre_par'):
            result.append({
                'id': p.id, 'type': 'vente_mobile', 'type_display': 'Règlement de vente (tournée)',
                'montant': float(p.montant),
                'mode_paiement': p.type_paiement,
                'mode_paiement_display': modes.get(p.type_paiement, p.type_paiement or ''),
                'date_paiement': p.date_paiement.isoformat(),
                'bon': p.vente.numero_vente,
                'solde_avant': None, 'solde_apres': None,
                'notes': '',
                'enregistre_par': _user(p.enregistre_par),
            })
        for p in EncaissementCommande.objects.filter(commande__client=client).select_related('commande', 'enregistre_par'):
            result.append({
                'id': p.id, 'type': 'commande', 'type_display': 'Paiement de commande',
                'montant': float(p.montant),
                'mode_paiement': p.type_paiement,
                'mode_paiement_display': p.get_type_paiement_display(),
                'date_paiement': p.date_paiement.isoformat(),
                'bon': p.commande.reference,
                'solde_avant': None, 'solde_apres': None,
                'notes': '',
                'enregistre_par': _user(p.enregistre_par),
            })
        result.sort(key=lambda r: r['date_paiement'], reverse=True)

        return Response({
            'client_id': client.id,
            'client_nom': f'{client.nom} {client.prenom}',
            'solde_actuel': float(client.solde or 0),
            'total_paiements': len(result),
            'paiements': result
        })

    def _clients_suivi(self, request):
        """Clients visibles dans le suivi des paiements (mêmes règles que dashboard_stats)."""
        from django.db.models import Q
        company = getattr(request, 'company', None)
        if company:
            return Client.objects.filter(Q(company=company) | Q(company__isnull=True))
        if request.user.is_superuser:
            return Client.objects.all()
        return Client.objects.filter(company__isnull=True)

    @action(detail=False, methods=['get'], permission_classes=[IsAuthenticated])
    def detail_bon(self, request):
        """Contenu d'un bon du suivi des paiements : GET ?cle=cmd-12 | vm-3 | vpc-40"""
        from .comptes_clients import detail_bon, _json
        res = detail_bon(request.query_params.get('cle') or '', self._clients_suivi(request))
        if res is None:
            return Response({'error': 'Bon introuvable'}, status=status.HTTP_404_NOT_FOUND)

        def conv(v):
            if isinstance(v, dict):
                return {k: conv(x) for k, x in v.items()}
            if isinstance(v, list):
                return [conv(x) for x in v]
            return _json(v)
        return Response(conv(res))

    @action(detail=False, methods=['get'], permission_classes=[IsAuthenticated])
    def suivi_paiements(self, request):
        """Suivi des paiements par client et par bon (Dashboard Soldes Clients, onglet « Suivi
        par bon »). GET ?du=AAAA-MM-JJ&au=AAAA-MM-JJ : bons de la période (payés ou non) et,
        par client, la dette antérieure et la situation globale (sans filtre de période)."""
        from django.db.models import Q
        from django.utils.dateparse import parse_date
        from .comptes_clients import suivi_bons, _json

        clients = self._clients_suivi(request)

        du = parse_date(request.query_params.get('du') or '')
        au = parse_date(request.query_params.get('au') or '')
        if du and au and du > au:
            du, au = au, du
        res = suivi_bons(clients, du, au)
        return Response({
            'du': du.isoformat() if du else None,
            'au': au.isoformat() if au else None,
            'bons': [{k: _json(v) for k, v in b.items()} for b in res['bons']],
            'clients': [{k: _json(v) for k, v in c.items()} for c in res['clients'].values()],
        })

    @action(detail=False, methods=['get'], permission_classes=[IsAuthenticated])
    def dashboard_stats(self, request):
        """
        Statistiques globales pour le dashboard de gestion des soldes clients
        """
        from django.db.models import Sum, Count, Q, F
        from django.utils import timezone
        from datetime import timedelta
        from decimal import Decimal

        # Récupérer la company de l'utilisateur
        company = getattr(request, 'company', None)

        # DEBUG: Log company and user info
        print(f"[DASHBOARD STATS] User: {request.user.username}, Company: {company}, Is staff: {request.user.is_staff}, Is superuser: {request.user.is_superuser}")

        # Filtrer les clients par company si disponible
        if company:
            # Clients de l'entreprise + clients sans entreprise (créés sur les téléphones),
            # comme le reste de l'application.
            clients = Client.objects.filter(Q(company=company) | Q(company__isnull=True))
            print(f"[DASHBOARD STATS] Filtering by company: {company}")
        elif request.user.is_superuser:
            # Les superusers voient tous les clients
            clients = Client.objects.all()
            print(f"[DASHBOARD STATS] User is staff/superuser, showing all clients")
        else:
            # Utilisateurs sans company voient les clients sans company
            clients = Client.objects.filter(company__isnull=True)
            print(f"[DASHBOARD STATS] User has no company, filtering by company__isnull=True")

        # Situation RÉELLE de chaque client (même calcul que le « Compte client ») : dette antérieure
        # + ventes téléphone et PC à crédit + commandes livrées non payées, moins l'avance.
        # Avant : seul le champ « solde » était lu, les crédits des ventes n'apparaissaient nulle part.
        from .comptes_clients import situations_clients
        sit = situations_clients(clients)
        infos = {c['id']: c for c in clients.values('id', 'nom', 'prenom', 'telephone', 'solde')}
        CENT = Decimal('0.01')

        total_clients = len(sit)
        debiteurs = [(cid, r) for cid, r in sit.items() if r['net'] > CENT]
        en_avance = [(cid, r) for cid, r in sit.items() if r['net'] < -CENT]
        clients_avec_dette = len(debiteurs)
        clients_avec_credit = len(en_avance)

        # Mêmes signes qu'avant pour l'écran : dettes en négatif, avances en positif
        total_dettes = -sum((r['net'] for _, r in debiteurs), Decimal('0'))
        total_credits = sum((-r['net'] for _, r in en_avance), Decimal('0'))
        solde_global = -sum((r['net'] for r in sit.values()), Decimal('0'))

        def _ligne(cid, r):
            c = infos.get(cid, {})
            return {'id': cid, 'nom': c.get('nom', ''), 'prenom': c.get('prenom', ''),
                    'telephone': c.get('telephone', ''), 'solde': -r['net'],
                    'dette': r['dette'], 'avance': r['avance']}

        # Top 10 clients avec le plus de dettes / le plus d'avance
        top_dettes = [_ligne(cid, r) for cid, r in sorted(debiteurs, key=lambda x: -x[1]['net'])[:10]]
        top_credits = [_ligne(cid, r) for cid, r in sorted(en_avance, key=lambda x: x[1]['net'])[:10]]

        # Documents encore dus (ventes téléphone + ventes PC + commandes livrées, hors dette antérieure)
        avec_dette_anterieure = [cid for cid, c in infos.items() if (c.get('solde') or 0) < 0]
        ventes_credit = sum(r['nb_documents'] for r in sit.values()) - len(avec_dette_anterieure)
        total_reste_a_payer = sum((r['dette'] for r in sit.values()), Decimal('0')) + sum(
            (Decimal(str(infos[cid]['solde'])) for cid in avec_dette_anterieure), Decimal('0'))

        # Paiements récents (30 derniers jours)
        date_limite = timezone.now() - timedelta(days=30)

        # Construire le filtre pour les paiements selon le contexte
        if company:
            paiements_filter = Q(client__company=company) | Q(client__company__isnull=True)
            ventes_filter = Q(client__company=company) | Q(client__company__isnull=True)
        elif request.user.is_superuser:
            paiements_filter = Q()
            ventes_filter = Q()
        else:
            paiements_filter = Q(client__company__isnull=True)
            ventes_filter = Q(client__company__isnull=True)

        paiements_recents = PaiementSolde.objects.filter(
            paiements_filter & Q(date_paiement__gte=date_limite)
        ).order_by('-date_paiement')[:20]

        paiements_data = [{
            'id': p.id,
            'client_nom': f'{p.client.nom} {p.client.prenom}',
            'montant': float(p.montant),
            'mode_paiement': p.get_mode_paiement_display(),
            'date_paiement': p.date_paiement.isoformat(),
            'solde_apres': float(p.solde_apres),
        } for p in paiements_recents]

        # Évolution des paiements (7 derniers jours)
        evolution_paiements = []
        for i in range(6, -1, -1):
            date = timezone.now().date() - timedelta(days=i)
            date_start = timezone.make_aware(timezone.datetime.combine(date, timezone.datetime.min.time()))
            date_end = timezone.make_aware(timezone.datetime.combine(date, timezone.datetime.max.time()))

            montant = PaiementSolde.objects.filter(
                paiements_filter & Q(date_paiement__gte=date_start, date_paiement__lte=date_end)
            ).aggregate(total=Sum('montant'))['total'] or Decimal('0')

            evolution_paiements.append({
                'date': date.strftime('%Y-%m-%d'),
                'montant': float(montant)
            })

        # Distribution par mode de paiement (30 derniers jours)
        modes_paiement = PaiementSolde.objects.filter(
            paiements_filter & Q(date_paiement__gte=date_limite)
        ).values('mode_paiement').annotate(
            count=Count('id'),
            total=Sum('montant')
        )

        modes_data = [{
            'mode': p['mode_paiement'],
            'mode_display': dict(PaiementSolde.MODE_PAIEMENT_CHOICES).get(p['mode_paiement'], p['mode_paiement']),
            'count': p['count'],
            'total': float(p['total'] or 0)
        } for p in modes_paiement]

        return Response({
            'stats_globales': {
                'total_clients': total_clients,
                'clients_avec_credit': clients_avec_credit,
                'clients_avec_dette': clients_avec_dette,
                'total_credits': float(total_credits),
                'total_dettes': float(total_dettes),
                'solde_global': float(solde_global),
                'ventes_credit': ventes_credit,
                'total_reste_a_payer': float(total_reste_a_payer),
            },
            'top_dettes': top_dettes,
            'top_credits': top_credits,
            'paiements_recents': paiements_data,
            'evolution_paiements': evolution_paiements,
            'modes_paiement': modes_data,
        })

class FournisseurViewSet(TenantFilterMixin, viewsets.ModelViewSet):
    queryset = Fournisseur.objects.all().order_by('libelle')
    serializer_class = FournisseurSerializer
    permission_classes = [IsAuthenticated]
    pagination_class = None

class ProduitViewSet(TenantFilterMixin, viewsets.ModelViewSet):
    queryset = Produit.objects.filter(is_active=True).select_related(
        'categorie', 'fournisseur', 'currency', 'company', 'entrepot_rattachement'
    ).prefetch_related(
        'mouvements',
        'conditionnements',
        Prefetch(
            'prix_multiples',
            queryset=PrixProduit.objects.select_related('code_prix', 'type_prix', 'currency')
        ),
    ).order_by('reference')
    serializer_class = ProduitSerializer
    permission_classes = [IsAuthenticated]
    filterset_fields = {
        'quantite': ['gte', 'lte'],
        'code_barre': ['exact', 'icontains'],
        'reference': ['exact', 'icontains'],
        'categorie': ['exact'],
        'fournisseur': ['exact'],
        'prixU': ['gte', 'lte']
    }
    @action(detail=True, methods=['get'])
    def stock(self, request, pk=None):
        p = self.get_object()
        moves_sum = p.mouvements.aggregate(total=Sum('delta')).get('total') or 0
        data = {
            'book_quantity': p.quantite,
            'moves_sum': moves_sum,
            'delta': moves_sum - p.quantite
        }
        return Response(data)
    
    @action(detail=False)
    def by_category(self, request):
        """Retourne les produits groupés par catégorie"""
        category_id = request.GET.get('category_id')
        if category_id:
            try:
                categorie = Categorie.objects.get(id=category_id, is_active=True)
                products = self.queryset.filter(categorie=categorie)
                serializer = self.get_serializer(products, many=True)
                return Response({
                    'categorie': CategorieSerializer(categorie).data,
                    'produits': serializer.data
                })
            except Categorie.DoesNotExist:
                return Response({'error': 'Catégorie non trouvée'}, status=404)
        
        # Si pas de category_id, retourner tous les produits groupés
        categories = Categorie.objects.filter(is_active=True, produits__is_active=True).distinct()
        result = []
        for cat in categories:
            products = self.queryset.filter(categorie=cat)
            result.append({
                'categorie': CategorieSerializer(cat).data,
                'produits': self.get_serializer(products, many=True).data
            })
        return Response(result)
    
    @action(detail=False)
    def low_stock(self, request):
        """Retourne les produits avec un stock faible"""
        products = self.queryset.filter(quantite__lte=F('seuil_alerte'))
        serializer = self.get_serializer(products, many=True)
        return Response(serializer.data)
    
    @action(detail=False)
    def critical_stock(self, request):
        """Retourne les produits avec un stock critique"""
        products = self.queryset.filter(quantite__lte=F('seuil_critique'))
        serializer = self.get_serializer(products, many=True)
        return Response(serializer.data)
    
    @action(detail=False)
    def out_of_stock(self, request):
        """Retourne les produits en rupture de stock"""
        products = self.queryset.filter(quantite__lte=0)
        serializer = self.get_serializer(products, many=True)
        return Response(serializer.data)
    
    @action(detail=False)
    def search(self, request):
        """Recherche de produits par nom, référence ou code-barres"""
        query = request.GET.get('q', '').strip()
        if not query:
            return Response([])
        
        products = self.queryset.filter(
            Q(designation__icontains=query) |
            Q(reference__icontains=query) |
            Q(code_barre__icontains=query)
        )[:20]  # Limiter à 20 résultats
        
        serializer = self.get_serializer(products, many=True)
        return Response(serializer.data)

    def perform_create(self, serializer):
        # Assigner la company de l'utilisateur connecté
        try:
            with transaction.atomic():
                if hasattr(self.request, 'company') and self.request.company is not None:
                    obj = serializer.save(company=self.request.company)
                else:
                    obj = serializer.save()
        except IntegrityError:
            # Filet de sécurité : doublon (company, reference/code_barre) -> 400 au lieu de 500
            from rest_framework.exceptions import ValidationError as DRFValidationError
            raise DRFValidationError(
                {'detail': "Un produit avec la même référence ou le même code-barres existe déjà."}
            )
        try:
            log_event(self.request, 'produit.create', target=obj, metadata={'id': obj.id, 'reference': getattr(obj, 'reference', None)})
        except Exception:
            pass

    @transaction.atomic
    def perform_update(self, serializer):
        # Verrouille la ligne le temps de l'écriture pour éviter qu'une édition
        # concurrente (formulaire produit vs mouvement de stock par entrepôt) ne soit perdue.
        Produit.objects.select_for_update().get(pk=serializer.instance.pk)
        obj = serializer.save()
        try:
            log_event(self.request, 'produit.update', target=obj, metadata={'id': obj.id})
        except Exception:
            pass

    def perform_destroy(self, instance):
        mid = instance.id
        ref = getattr(instance, 'reference', None)
        super().perform_destroy(instance)
        try:
            log_event(self.request, 'produit.delete', target=None, metadata={'id': mid, 'reference': ref})
        except Exception:
            pass
    def destroy(self, request, *args, **kwargs):
        """Suppression logique (soft delete) du produit"""
        instance = self.get_object()

        try:
            # Marquer comme inactif au lieu de supprimer
            instance.is_active = False
            instance.save()

            # Enregistrer l'audit log
            log_event(
                request=request,
                action='produit.delete',
                target=instance,
                metadata={'reference': instance.reference}
            )

            return Response(
                {'message': 'Produit désactivé avec succès'},
                status=status.HTTP_204_NO_CONTENT
            )
        except Exception as e:
            logger.exception(f"Erreur lors de la suppression du produit {instance.id}: {e}")
            return Response(
                {'error': str(e)},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

class AchatViewSet(TenantFilterMixin, viewsets.ModelViewSet):
    queryset = Achat.objects.select_related(
        'produit', 'produit__currency', 'fournisseur', 'warehouse'
    ).order_by('date_Achat')
    serializer_class = AchatSerializer
    permission_classes = [IsAuthenticated]

    def _depot_achat(self, serializer, actuel=None):
        """Dépôt de l'achat : celui choisi (de l'entreprise), sinon l'actuel, sinon le dépôt par défaut."""
        from rest_framework.exceptions import ValidationError as DRFValidationError
        from .securite_encaissements import company_connectee
        from .stock_utils import depot_par_defaut
        company = company_connectee(self.request)
        w = serializer.validated_data.get('warehouse') if 'warehouse' in serializer.validated_data else actuel
        if w is None and 'warehouse' not in serializer.validated_data:
            wid = self.request.data.get('warehouse_id')
            if wid:
                w = Warehouse.objects.filter(pk=wid).first() if str(wid).isdigit() else None
        w = w or depot_par_defaut(company)
        if w is None:
            raise DRFValidationError({'detail': 'Choisissez un dépôt pour cet achat'})
        if not self.request.user.is_superuser and not SystemConfig.warehouses_of(company).filter(pk=w.pk).exists():
            raise DRFValidationError({'detail': 'Dépôt introuvable'})
        return w

    def perform_create(self, serializer):
        """Achat + entrée en stock dans le dépôt, tout ou rien (plus d'erreur de stock masquée)."""
        from rest_framework.exceptions import ValidationError as DRFValidationError
        from django.core.exceptions import ValidationError as DjangoValidationError
        from .stock_utils import appliquer_mouvement, message_erreur
        from django.utils import timezone as _tz
        w = self._depot_achat(serializer)
        extra = {'warehouse': w}
        if not serializer.validated_data.get('date_Achat'):
            extra['date_Achat'] = _tz.localdate()   # date-heure dans un champ date -> erreur 500
        if getattr(self.request, 'company', None) is not None:
            extra['company'] = self.request.company
        try:
            with transaction.atomic():
                obj = serializer.save(**extra)
                appliquer_mouvement(obj.produit, w, int(obj.quantite or 0), 'ACHAT', ref_id=str(obj.id),
                                    note=f"Achat #{obj.id}", user=self.request.user)
        except DjangoValidationError as e:
            raise DRFValidationError({'detail': message_erreur(e)})
        try:
            log_event(self.request, 'achat.create', target=obj, metadata={'id': obj.id})
        except Exception:
            pass

    def perform_update(self, serializer):
        """Modification : on retire l'ancienne entrée (ancien produit/dépôt/quantité) et on applique la nouvelle.
        Achat ancien sans dépôt : seule la différence de quantité est appliquée au dépôt."""
        from rest_framework.exceptions import ValidationError as DRFValidationError
        from django.core.exceptions import ValidationError as DjangoValidationError
        from .stock_utils import appliquer_mouvement, message_erreur
        ancien = Achat.objects.select_related('produit', 'warehouse').get(pk=serializer.instance.pk)
        w = self._depot_achat(serializer, actuel=ancien.warehouse)
        old_qty = int(ancien.quantite or 0)
        try:
            with transaction.atomic():
                obj = serializer.save(warehouse=w)
                new_qty = int(obj.quantite or 0)
                ref = str(obj.id)
                if ancien.warehouse_id and (ancien.warehouse_id != w.id or ancien.produit_id != obj.produit_id):
                    appliquer_mouvement(ancien.produit, ancien.warehouse, -old_qty, 'ACHAT', ref_id=ref,
                                        note=f"Modification achat #{obj.id} (retrait)", user=self.request.user)
                    appliquer_mouvement(obj.produit, w, new_qty, 'ACHAT', ref_id=ref,
                                        note=f"Modification achat #{obj.id}", user=self.request.user)
                elif ancien.produit_id != obj.produit_id:
                    appliquer_mouvement(obj.produit, w, new_qty, 'ACHAT', ref_id=ref,
                                        note=f"Modification achat #{obj.id}", user=self.request.user)
                else:
                    appliquer_mouvement(obj.produit, w, new_qty - old_qty, 'ACHAT', ref_id=ref,
                                        note=f"Modification achat #{obj.id}", user=self.request.user)
        except DjangoValidationError as e:
            raise DRFValidationError({'detail': message_erreur(e)})
        try:
            log_event(self.request, 'achat.update', target=obj, metadata={'id': obj.id})
        except Exception:
            pass

    def perform_destroy(self, instance):
        """Suppression : l'entrée en stock de l'achat est retirée de son dépôt (refusé si déjà vendue)."""
        from rest_framework.exceptions import ValidationError as DRFValidationError
        from django.core.exceptions import ValidationError as DjangoValidationError
        from .stock_utils import appliquer_mouvement, message_erreur
        mid = instance.id
        try:
            with transaction.atomic():
                if instance.warehouse_id:
                    appliquer_mouvement(instance.produit, instance.warehouse, -int(instance.quantite or 0), 'ACHAT',
                                        ref_id=str(mid), note=f"Suppression achat #{mid}", user=self.request.user)
                super().perform_destroy(instance)
        except DjangoValidationError as e:
            raise DRFValidationError({'detail': "Impossible de supprimer l'achat : " + message_erreur(e)})
        try:
            log_event(self.request, 'achat.delete', target=None, metadata={'id': mid})
        except Exception:
            pass

class BonLivraisonViewSet(TenantFilterMixin, viewsets.ModelViewSet):
    queryset = BonLivraison.objects.all().order_by('-date_creation')
    serializer_class = BonLivraisonSerializer
    permission_classes = [IsAuthenticated]
    pagination_class = None
    filterset_fields = ['statut', 'client']

    def perform_create(self, serializer):
        # Assigner la company de l'utilisateur connecté
        if hasattr(self.request, 'company') and self.request.company is not None:
            obj = serializer.save(company=self.request.company)
        else:
            obj = serializer.save()
        try:
            log_event(self.request, 'bonlivraison.create', target=obj, metadata={'id': obj.id, 'numero': getattr(obj, 'numero', None)})
        except Exception:
            pass

    def perform_update(self, serializer):
        obj = serializer.save()
        try:
            log_event(self.request, 'bonlivraison.update', target=obj, metadata={'id': obj.id})
        except Exception:
            pass

    def perform_destroy(self, instance):
        mid = instance.id
        num = getattr(instance, 'numero', None)
        super().perform_destroy(instance)
        try:
            log_event(self.request, 'bonlivraison.delete', target=None, metadata={'id': mid, 'numero': num})
        except Exception:
            pass

    @action(detail=True, methods=['post'])
    def valider(self, request, pk=None):
        bon = self.get_object()
        if bon.statut != 'draft':
            return Response({'detail': 'Seuls les bons en brouillon peuvent être validés.'}, status=400)
        with transaction.atomic():
            bon = BonLivraison.objects.select_for_update().get(pk=bon.pk)
            if bon.statut != 'draft':
                return Response({'detail': 'Seuls les bons en brouillon peuvent être validés.'}, status=400)
            # Le BL n'a pas de dépôt : la sortie se fait du dépôt par défaut de l'entreprise,
            # en contrôlant le stock DE CE DÉPÔT (et non le total produit).
            from .stock_utils import appliquer_mouvement, stock_depot
            w = SystemConfig.ensure_default_warehouse(bon.company)
            lignes = list(bon.lignes.select_related('produit'))
            besoins = {}
            for l in lignes:
                besoins[l.produit_id] = besoins.get(l.produit_id, 0) + int(l.quantite or 0)
            insuffisants = []
            for l in lignes:
                if l.produit_id not in besoins:
                    continue
                dispo = stock_depot(l.produit, w)
                if dispo < besoins[l.produit_id]:
                    insuffisants.append({'produit': l.produit_id, 'designation': l.produit.designation,
                                         'stock': dispo, 'demande': besoins[l.produit_id]})
                besoins.pop(l.produit_id)
            if insuffisants:
                txt = ', '.join(f"{x['designation']} ({x['stock']} disponible(s), {x['demande']} demandé(s))" for x in insuffisants)
                return Response({'detail': f"Stock insuffisant dans {w.name} : {txt}", 'lignes': insuffisants}, status=400)
            for l in lignes:
                appliquer_mouvement(l.produit, w, -int(l.quantite or 0), 'BL', ref_id=str(bon.id),
                                    note=f'BL {bon.numero}', user=request.user)
            bon.statut = 'validated'
            bon.save(update_fields=['statut'])
        try:
            log_event(self.request, 'bonlivraison.validate', target=bon, metadata={'id': bon.id, 'numero': getattr(bon, 'numero', None)})
        except Exception:
            pass
        return Response({'detail': 'Bon validé'}, status=200)

    @action(detail=True, methods=['get'])
    def printable(self, request, pk=None):
        from django.http import HttpResponse

        bl  = self.get_object()
        cfg = SystemConfig.get_solo(bl.company)
        company = bl.company
        client  = bl.client

        def _e(v): return _html.escape(str(v or ''))

        co_name    = _e(cfg.ticket_company_name or (company.name if company else ''))
        co_adresse = _e(cfg.ticket_company_address or (company.adresse if company else ''))
        co_tel     = _e(cfg.ticket_company_phone or (company.telephone if company else ''))
        co_email   = _e(company.email if company else '')
        co_tax     = _e(company.tax_id if company else '')

        cl_nom     = _e(f'{client.nom} {client.prenom}'.strip())
        cl_adresse = _e(client.adresse or '')
        cl_tel     = _e(client.telephone or '')
        cl_email   = _e(client.email or '')
        cl_rc      = _e(client.rc or '')
        cl_nif     = _e(client.nif or '')
        cl_nis     = _e(client.nis or '')
        cl_ai      = _e(client.ai or '')

        fmt_date = lambda d: d.strftime('%d/%m/%Y') if d else '—'
        date_bl  = fmt_date(bl.date_creation)

        # Vente liée (si elle existe)
        vente_liee = bl.ventes.select_related().first()
        date_vente  = fmt_date(vente_liee.date_vente.date() if vente_liee and hasattr(vente_liee.date_vente, 'date') else (vente_liee.date_vente if vente_liee else None))
        vente_numero = _e(vente_liee.numero if vente_liee else '—')

        def fmt(v):
            v = Decimal(str(v or 0))
            entier, dec = f'{v:.2f}'.split('.')
            entier_fmt = ''
            for i, c in enumerate(reversed(entier)):
                if i and i % 3 == 0:
                    entier_fmt = ' ' + entier_fmt
                entier_fmt = c + entier_fmt
            return f'{entier_fmt},{dec} DA'

        lignes = list(bl.lignes.select_related('produit').prefetch_related('produit__conditionnements'))
        total_ht = Decimal('0')
        rows_html = ''
        for l in lignes:
            designation = _e(getattr(l.produit, 'designation', '') or '')
            montant = l.prixU_snapshot * l.quantite
            total_ht += montant
            upc = l.produit.get_unites_par_carton() if l.produit_id else 1
            rows_html += f"""
            <tr>
              <td>{designation}</td>
              <td class="r">{f'{l.quantite:,}'.replace(',', ' ')} Unité(s)</td>
              <td class="c">{nb_cartons(l.quantite, upc)}</td>
              <td class="r">{fmt(l.prixU_snapshot)}</td>
              <td class="r">—</td>
              <td class="r">—</td>
              <td class="r">{fmt(montant)}</td>
            </tr>"""

        lettres = _nombre_en_lettres(total_ht)

        fiscal_client = ''
        if cl_rc or cl_nif:
            fiscal_client += f'<div class="fiscal">RC : {cl_rc}&nbsp;&nbsp;&nbsp;NIF : {cl_nif}</div>'
        if cl_nis or cl_ai:
            fiscal_client += f'<div class="fiscal">NIS : {cl_nis}&nbsp;&nbsp;&nbsp;ART : {cl_ai}</div>'
        if cl_tel or cl_email:
            fiscal_client += f'<div class="fiscal">Tél : {cl_tel}'
            if cl_email:
                fiscal_client += f'&nbsp;&nbsp;&nbsp;Email : {cl_email}'
            fiscal_client += '</div>'

        html_doc = f"""<!DOCTYPE html>
<html lang="fr">
<head>
  <meta charset="utf-8">
  <title>Bon de Livraison {_e(bl.numero)}</title>
  <style>
    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    .c {{ text-align: center; }}
    body {{ font-family: Arial, Helvetica, sans-serif; font-size: 11px; color: #222; background: #fff; padding: 28px 32px; }}
    .header {{ display: flex; justify-content: space-between; align-items: flex-start; margin-bottom: 24px; }}
    .logo {{ font-size: 26px; font-style: italic; color: #b07830; font-weight: 300; letter-spacing: 1px; }}
    .company-info {{ text-align: right; font-size: 10.5px; color: #444; line-height: 1.6; }}
    .company-info strong {{ font-size: 12px; color: #222; }}
    .client-block {{ margin-bottom: 18px; font-size: 10.5px; line-height: 1.7; }}
    .client-block .client-name {{ font-weight: bold; font-size: 12px; text-transform: uppercase; }}
    .fiscal {{ color: #444; }}
    .facture-title {{ font-size: 22px; font-weight: bold; color: #b07830; margin: 20px 0 14px; }}
    .dates-row {{ width: 100%; border-collapse: collapse; margin-bottom: 16px; }}
    .dates-row th {{ background: #f0f0f0; border: 1px solid #ccc; padding: 5px 10px; font-size: 10px; color: #666; font-weight: normal; text-align: center; }}
    .dates-row td {{ border: 1px solid #ccc; padding: 5px 10px; text-align: center; font-size: 11px; }}
    .items-table {{ width: 100%; border-collapse: collapse; margin-bottom: 18px; }}
    .items-table thead tr {{ background: #f0f0f0; border-top: 2px solid #b07830; border-bottom: 1px solid #ccc; }}
    .items-table th {{ padding: 7px 8px; text-align: left; font-size: 10.5px; color: #444; font-weight: bold; border: 1px solid #ddd; }}
    .items-table td {{ padding: 6px 8px; border: 1px solid #e0e0e0; vertical-align: middle; }}
    .items-table tbody tr:nth-child(even) {{ background: #fafafa; }}
    .r {{ text-align: right; }}
    .totals-wrap {{ display: flex; justify-content: flex-end; margin-bottom: 14px; }}
    .totals-table {{ width: 340px; border-collapse: collapse; font-size: 11px; }}
    .totals-table td {{ padding: 5px 10px; border: 1px solid #ddd; }}
    .totals-table .label {{ color: #444; }}
    .totals-table .amount {{ text-align: right; font-weight: bold; }}
    .totals-table .row-total {{ background: #f5c4a0; }}
    .totals-table .row-ttc {{ background: #e8935a; color: #fff; font-weight: bold; }}
    .totals-table .mention {{ font-size: 9px; color: #666; font-style: italic; border: none; padding-top: 3px; text-align: right; }}
    .lettres {{ font-style: italic; font-size: 10.5px; color: #333; border-top: 1px dashed #ccc; padding-top: 8px; margin-bottom: 32px; }}
    .signatures {{ display: flex; justify-content: space-between; margin-bottom: 40px; }}
    .sig-box {{ width: 200px; border-top: 1px solid #999; text-align: center; padding-top: 6px; font-size: 10px; color: #666; }}
    .footer {{ border-top: 1.5px solid #b07830; padding-top: 10px; display: flex; justify-content: space-between; font-size: 9.5px; color: #444; line-height: 1.6; }}
    .footer-col {{ width: 32%; }}
    .footer-col strong {{ color: #222; font-size: 10px; }}
    .print-btn {{ position: fixed; top: 16px; right: 16px; padding: 8px 18px; background: #b07830; color: #fff; border: none; border-radius: 4px; cursor: pointer; font-size: 13px; font-family: Arial, sans-serif; box-shadow: 0 2px 6px rgba(0,0,0,0.2); }}
    .print-btn:hover {{ background: #8a5e22; }}
    @media print {{ .print-btn {{ display: none; }} body {{ padding: 10px 14px; }} }}
  </style>
</head>
<body>
  <button class="print-btn" onclick="window.print()">🖨 Imprimer</button>

  <div class="header">
    <div class="logo">{co_name}</div>
    <div class="company-info">
      <strong>{co_name}</strong><br>
      {co_adresse.replace(chr(10), '<br>')}<br>
      {'Tél : ' + co_tel if co_tel else ''}
      {'&nbsp;&nbsp;|&nbsp;&nbsp;' + co_email if co_email else ''}
    </div>
  </div>

  <div class="client-block">
    <div class="client-name">{cl_nom}</div>
    <div>{cl_adresse}</div>
    {fiscal_client}
  </div>

  <div class="facture-title">Bon de Livraison {_e(bl.numero)}</div>

  <table class="dates-row">
    <thead>
      <tr>
        <th>Date de livraison</th>
        <th>Date de vente</th>
        <th>N° BL</th>
        <th>N° Vente / Référence</th>
      </tr>
    </thead>
    <tbody>
      <tr>
        <td>{date_bl}</td>
        <td>{date_vente}</td>
        <td>{_e(bl.numero)}</td>
        <td>{vente_numero}</td>
      </tr>
    </tbody>
  </table>

  <table class="items-table">
    <thead>
      <tr>
        <th>Désignation</th>
        <th class="r">Quantité</th>
        <th class="c">Nb cartons</th>
        <th class="r">Prix unitaire</th>
        <th class="r">Remise</th>
        <th class="r">TVA</th>
        <th class="r">Montant</th>
      </tr>
    </thead>
    <tbody>{rows_html}</tbody>
  </table>

  <div class="totals-wrap">
    <table class="totals-table">
      <tr>
        <td class="label">Montant hors taxes</td>
        <td class="amount">{fmt(total_ht)}</td>
      </tr>
      <tr class="row-total">
        <td class="label">Total</td>
        <td class="amount">{fmt(total_ht)}</td>
      </tr>
      <tr class="row-ttc">
        <td>NET TTC</td>
        <td class="amount">{fmt(total_ht)}</td>
      </tr>
      <tr><td colspan="2" class="mention">Montant total en toutes lettres</td></tr>
      <tr><td colspan="2" class="mention">Les montants sont indiqués en Dinars Algériens (DA)</td></tr>
    </table>
  </div>

  <div class="lettres">
    <strong>Totalité en lettres :</strong> {_html.escape(lettres)}
  </div>

  <div class="signatures">
    <div class="sig-box">Réceptionnaire</div>
    <div class="sig-box">Livreur</div>
  </div>

  <div class="footer">
    <div class="footer-col"><strong>{co_name}</strong><br>{co_adresse.replace(chr(10), '<br>')}</div>
    <div class="footer-col">{('NIF : ' + co_tax + '<br>') if co_tax else ''}</div>
    <div class="footer-col" style="text-align:right">
      {('Tél : ' + co_tel + '<br>') if co_tel else ''}
      {('Email : ' + co_email) if co_email else ''}
    </div>
  </div>

</body>
</html>"""
        return HttpResponse(html_doc, content_type='text/html; charset=utf-8')

class FactureViewSet(TenantFilterMixin, viewsets.ModelViewSet):
    queryset = Facture.objects.all().order_by('-date_emission')
    serializer_class = FactureSerializer
    permission_classes = [IsAuthenticated]

    def perform_create(self, serializer):
        # Assigner la company de l'utilisateur connecté
        if hasattr(self.request, 'company') and self.request.company is not None:
            obj = serializer.save(company=self.request.company)
        else:
            obj = serializer.save()
        try:
            log_event(self.request, 'facture.create', target=obj, metadata={'id': obj.id, 'numero': getattr(obj, 'numero', None)})
        except Exception:
            pass

    def perform_update(self, serializer):
        instance = self.get_object()
        if instance.statut != 'draft':
            raise serializers.ValidationError('Modification interdite: la facture n\'est plus en brouillon.')
        return super().perform_update(serializer)

    def perform_destroy(self, instance):
        if instance.statut in ('issued', 'paid'):
            raise serializers.ValidationError('Suppression interdite: la facture est émise ou payée.')
        try:
            log_event(self.request, 'facture.delete', metadata={'id': instance.id, 'numero': getattr(instance, 'numero', None), 'statut': instance.statut})
        except Exception:
            pass
        return super().perform_destroy(instance)

    @action(detail=False, methods=['post'])
    def from_bl(self, request):
        try:
            bl_id = request.data.get('bon_livraison')
            tva_rate = request.data.get('tva_rate', 0)  # 0 % par défaut (prix déjà définitifs)
            numero = request.data.get('numero')

            if not bl_id:
                return Response({'detail': 'bon_livraison requis'}, status=400)

            try:
                bl = BonLivraison.objects.select_related('client').prefetch_related('lignes__produit').get(pk=bl_id)
            except BonLivraison.DoesNotExist:
                return Response({'detail': 'Bon de livraison introuvable'}, status=404)

            if bl.statut != 'validated':
                return Response({'detail': 'Le bon de livraison doit être validé'}, status=400)

            if bl.factures.filter(statut__in=['draft', 'issued', 'paid']).exists():
                return Response({'detail': 'Une facture existe déjà pour ce bon de livraison'}, status=400)

            if not bl.client:
                return Response({'detail': 'Le bon de livraison doit avoir un client associé'}, status=400)

            # Numéro automatique si absent
            if not numero:
                # Générer un numéro unique en vérifiant les doublons
                base = 'FA-'
                n = Facture.objects.count() + 1
                while True:
                    candidate = f"{base}{n:05d}"
                    if not Facture.objects.filter(numero=candidate).exists():
                        numero = candidate
                        break
                    n += 1

            # Créer la facture avec une date (pas datetime)
            from datetime import date

            # Récupérer la company de l'utilisateur ou du BL
            company = None
            if hasattr(request, 'company') and request.company:
                company = request.company
            elif bl.company:
                company = bl.company

            facture = Facture.objects.create(
                company=company,
                numero=numero,
                date_emission=date.today(),  # Forcer une date, pas un datetime
                client=bl.client,
                bon_livraison=bl,
                tva_rate=tva_rate,
                statut='draft'
            )

            # Remise globale de la vente d'origine (Vente.remise_percent) : la facture doit
            # reprendre les montants NETS, comme Vente.recompute_totals() (les promotions
            # sont déjà comprises dans le prix des lignes du BL).
            from decimal import Decimal, ROUND_HALF_UP
            vente_origine = Vente.objects.filter(bon_livraison=bl).order_by('id').first()
            remise_pct = Decimal(str(getattr(vente_origine, 'remise_percent', 0) or 0))
            coef = (Decimal('100') - remise_pct) / Decimal('100') if remise_pct > 0 else Decimal('1')

            for l in bl.lignes.all():
                prix = Decimal(str(l.prixU_snapshot or 0))  # prix du BL, pas le prix actuel du produit
                if coef != 1:
                    prix = (prix * coef).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
                LigneFacture.objects.create(
                    facture=facture,
                    produit=l.produit,
                    designation=l.produit.designation,
                    quantite=l.quantite,
                    prixU_snapshot=prix,
                )

            facture.recompute_totals()
            facture.save(update_fields=['total_ht', 'total_tva', 'total_ttc'])

            try:
                log_event(self.request, 'facture.create_from_bl', target=facture, metadata={
                    'id': facture.id, 'numero': facture.numero, 'bl_id': bl.id
                })
            except Exception:
                pass

            return Response(FactureSerializer(facture).data, status=201)

        except Exception as e:
            logger.exception('Erreur lors de la création de facture depuis BL: %s', e)
            return Response({'detail': "La facture n'a pas pu être créée. Réessayez ; si le problème continue, contactez le support."}, status=500)

    @action(detail=True, methods=['get'])
    def printable(self, request, pk=None):
        from django.http import HttpResponse

        f = self.get_object()
        cfg = SystemConfig.get_solo(f.company)
        company  = f.company
        client   = f.client
        bl       = f.bon_livraison

        # ── Données entreprise ──────────────────────────────────────────────
        def _e(v): return _html.escape(str(v or ''))

        co_name    = _e(cfg.ticket_company_name or (company.name if company else ''))
        co_adresse = _e(cfg.ticket_company_address or (company.adresse if company else ''))
        co_tel     = _e(cfg.ticket_company_phone or (company.telephone if company else ''))
        co_email   = _e(company.email if company else '')
        co_tax     = _e(company.tax_id if company else '')

        # ── Données client ──────────────────────────────────────────────────
        cl_nom     = _e(f'{client.nom} {client.prenom}'.strip())
        cl_adresse = _e(client.adresse or '')
        cl_tel     = _e(client.telephone or '')
        cl_email   = _e(client.email or '')
        cl_rc      = _e(client.rc or '')
        cl_nif     = _e(client.nif or '')
        cl_nis     = _e(client.nis or '')
        cl_ai      = _e(client.ai or '')

        # ── Dates ───────────────────────────────────────────────────────────
        fmt_date = lambda d: d.strftime('%d/%m/%Y') if d else '—'
        date_facture = fmt_date(f.date_emission)
        date_bl      = fmt_date(bl.date_creation) if bl else '—'
        bl_numero    = _e(bl.numero if bl else '—')

        # ── Formatage montants ──────────────────────────────────────────────
        def fmt(v):
            v = Decimal(str(v or 0))
            entier, dec = f'{v:.2f}'.split('.')
            entier_fmt = ''
            for i, c in enumerate(reversed(entier)):
                if i and i % 3 == 0:
                    entier_fmt = ' ' + entier_fmt
                entier_fmt = c + entier_fmt
            return f'{entier_fmt},{dec} DA'

        # ── Lignes du tableau ───────────────────────────────────────────────
        lignes = list(f.lignes.all())
        rows_html = ''
        for l in lignes:
            remise = Decimal('0')
            montant_ht = l.prixU_snapshot * l.quantite
            rows_html += f"""
            <tr>
              <td>{_e(l.designation)}</td>
              <td class="r">{l.quantite:,} Unité(s)</td>
              <td class="r">{l.prixU_snapshot:.4f}</td>
              <td class="r">{remise:.2f}</td>
              <td class="r">{int(f.tva_rate)}%</td>
              <td class="r">{fmt(montant_ht)}</td>
            </tr>"""

        # ── Montant en lettres ──────────────────────────────────────────────
        lettres = _nombre_en_lettres(f.total_ttc)

        # ── Infos client fiscales (conditionnel) ────────────────────────────
        fiscal_client = ''
        if cl_rc or cl_nif:
            fiscal_client += f'<div class="fiscal">RC : {cl_rc}&nbsp;&nbsp;&nbsp;NIF : {cl_nif}</div>'
        if cl_nis or cl_ai:
            fiscal_client += f'<div class="fiscal">NIS : {cl_nis}&nbsp;&nbsp;&nbsp;ART : {cl_ai}</div>'
        if cl_tel or cl_email:
            fiscal_client += f'<div class="fiscal">Tél : {cl_tel}'
            if cl_email:
                fiscal_client += f'&nbsp;&nbsp;&nbsp;Email : {cl_email}'
            fiscal_client += '</div>'

        html_doc = f"""<!DOCTYPE html>
<html lang="fr">
<head>
  <meta charset="utf-8">
  <title>Facture {_e(f.numero)}</title>
  <style>
    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    body {{
      font-family: Arial, Helvetica, sans-serif;
      font-size: 11px;
      color: #222;
      background: #fff;
      padding: 28px 32px;
    }}

    /* ── En-tête ── */
    .header {{
      display: flex;
      justify-content: space-between;
      align-items: flex-start;
      margin-bottom: 24px;
    }}
    .logo {{
      font-size: 26px;
      font-style: italic;
      color: #b07830;
      font-weight: 300;
      letter-spacing: 1px;
    }}
    .company-info {{
      text-align: right;
      font-size: 10.5px;
      color: #444;
      line-height: 1.6;
    }}
    .company-info strong {{ font-size: 12px; color: #222; }}

    /* ── Bloc client ── */
    .client-block {{
      margin-bottom: 18px;
      font-size: 10.5px;
      line-height: 1.7;
    }}
    .client-block .client-name {{
      font-weight: bold;
      font-size: 12px;
      text-transform: uppercase;
    }}
    .fiscal {{ color: #444; }}

    /* ── Titre facture ── */
    .facture-title {{
      font-size: 22px;
      font-weight: bold;
      color: #b07830;
      margin: 20px 0 14px;
    }}

    /* ── Ligne de dates ── */
    .dates-row {{
      width: 100%;
      border-collapse: collapse;
      margin-bottom: 16px;
    }}
    .dates-row th {{
      background: #f0f0f0;
      border: 1px solid #ccc;
      padding: 5px 10px;
      font-size: 10px;
      color: #666;
      font-weight: normal;
      text-align: center;
    }}
    .dates-row td {{
      border: 1px solid #ccc;
      padding: 5px 10px;
      text-align: center;
      font-size: 11px;
    }}

    /* ── Tableau des articles ── */
    .items-table {{
      width: 100%;
      border-collapse: collapse;
      margin-bottom: 18px;
    }}
    .items-table thead tr {{
      background: #f0f0f0;
      border-top: 2px solid #b07830;
      border-bottom: 1px solid #ccc;
    }}
    .items-table th {{
      padding: 7px 8px;
      text-align: left;
      font-size: 10.5px;
      color: #444;
      font-weight: bold;
      border: 1px solid #ddd;
    }}
    .items-table td {{
      padding: 6px 8px;
      border: 1px solid #e0e0e0;
      vertical-align: middle;
    }}
    .items-table tbody tr:nth-child(even) {{ background: #fafafa; }}
    .r {{ text-align: right; }}

    /* ── Bloc totaux ── */
    .totals-wrap {{
      display: flex;
      justify-content: flex-end;
      margin-bottom: 14px;
    }}
    .totals-table {{
      width: 340px;
      border-collapse: collapse;
      font-size: 11px;
    }}
    .totals-table td {{
      padding: 5px 10px;
      border: 1px solid #ddd;
    }}
    .totals-table .label {{ color: #444; }}
    .totals-table .amount {{ text-align: right; font-weight: bold; }}
    .totals-table .row-total {{ background: #f5c4a0; }}
    .totals-table .row-ttc   {{ background: #e8935a; color: #fff; font-weight: bold; }}
    .totals-table .mention   {{
      font-size: 9px; color: #666; font-style: italic;
      border: none; padding-top: 3px; text-align: right;
    }}

    /* ── Paiement + lettres ── */
    .payment-block {{
      margin-bottom: 14px;
      font-size: 10.5px;
      line-height: 1.8;
      color: #333;
    }}
    .lettres {{
      font-style: italic;
      font-size: 10.5px;
      color: #333;
      border-top: 1px dashed #ccc;
      padding-top: 8px;
      margin-bottom: 32px;
    }}

    /* ── Zone signature ── */
    .signature {{
      display: flex;
      justify-content: flex-end;
      margin-bottom: 40px;
    }}
    .signature-box {{
      width: 200px;
      border-top: 1px solid #999;
      text-align: center;
      padding-top: 6px;
      font-size: 10px;
      color: #666;
    }}

    /* ── Pied de page ── */
    .footer {{
      border-top: 1.5px solid #b07830;
      padding-top: 10px;
      display: flex;
      justify-content: space-between;
      font-size: 9.5px;
      color: #444;
      line-height: 1.6;
    }}
    .footer-col {{ width: 32%; }}
    .footer-col strong {{ color: #222; font-size: 10px; }}

    /* ── Bouton impression ── */
    .print-btn {{
      position: fixed;
      top: 16px;
      right: 16px;
      padding: 8px 18px;
      background: #b07830;
      color: #fff;
      border: none;
      border-radius: 4px;
      cursor: pointer;
      font-size: 13px;
      font-family: Arial, sans-serif;
      box-shadow: 0 2px 6px rgba(0,0,0,0.2);
    }}
    .print-btn:hover {{ background: #8a5e22; }}

    @media print {{
      .print-btn {{ display: none; }}
      body {{ padding: 10px 14px; }}
    }}
  </style>
</head>
<body>
  <button class="print-btn" onclick="window.print()">🖨 Imprimer</button>

  <!-- En-tête -->
  <div class="header">
    <div class="logo">{co_name}</div>
    <div class="company-info">
      <strong>{co_name}</strong><br>
      {co_adresse.replace(chr(10), '<br>')}<br>
      {'Tél : ' + co_tel if co_tel else ''}
      {'&nbsp;&nbsp;|&nbsp;&nbsp;' + co_email if co_email else ''}
    </div>
  </div>

  <!-- Bloc client -->
  <div class="client-block">
    <div class="client-name">{cl_nom}</div>
    <div>{cl_adresse}</div>
    {fiscal_client}
  </div>

  <!-- Titre facture -->
  <div class="facture-title">Facture {_e(f.numero)}</div>

  <!-- Ligne de dates -->
  <table class="dates-row">
    <thead>
      <tr>
        <th>Date d'émission</th>
        <th>Date BL</th>
        <th>Date facture</th>
        <th>N° BL / Référence</th>
      </tr>
    </thead>
    <tbody>
      <tr>
        <td>{date_facture}</td>
        <td>{date_bl}</td>
        <td>{date_facture}</td>
        <td>{bl_numero}</td>
      </tr>
    </tbody>
  </table>

  <!-- Tableau des articles -->
  <table class="items-table">
    <thead>
      <tr>
        <th>Désignation</th>
        <th class="r">Quantité</th>
        <th class="r">Prix unitaire</th>
        <th class="r">Remise</th>
        <th class="r">TVA</th>
        <th class="r">Montant</th>
      </tr>
    </thead>
    <tbody>
      {rows_html}
    </tbody>
  </table>

  <!-- Totaux -->
  <div class="totals-wrap">
    <table class="totals-table">
      <tr>
        <td class="label">Montant hors taxes</td>
        <td class="amount">{fmt(f.total_ht)}</td>
      </tr>
      <tr>
        <td class="label">TVA {int(f.tva_rate)}%</td>
        <td class="amount">{fmt(f.total_tva)}</td>
      </tr>
      <tr class="row-total">
        <td class="label">Total</td>
        <td class="amount">{fmt(f.total_ttc)}</td>
      </tr>
      <tr class="row-ttc">
        <td>NET TTC</td>
        <td class="amount">{fmt(f.total_ttc)}</td>
      </tr>
      <tr>
        <td colspan="2" class="mention">Montant total en toutes lettres</td>
      </tr>
      <tr>
        <td colspan="2" class="mention">Les montants sont indiqués en Dinars Algériens (DA)</td>
      </tr>
    </table>
  </div>

  <!-- Infos paiement -->
  <div class="payment-block">
    <strong>Confirmation de paiement :</strong> {_e(f.numero)}<br>
    <strong>Mode de paiement :</strong> Virement
  </div>

  <!-- Montant en lettres -->
  <div class="lettres">
    <strong>Totalité en lettres :</strong> {_html.escape(lettres)}
  </div>

  <!-- Zone signature -->
  <div class="signature">
    <div class="signature-box">Signature &amp; Cachet</div>
  </div>

  <!-- Pied de page -->
  <div class="footer">
    <div class="footer-col">
      <strong>{co_name}</strong><br>
      {co_adresse.replace(chr(10), '<br>')}
    </div>
    <div class="footer-col">
      {('NIF : ' + co_tax + '<br>') if co_tax else ''}
    </div>
    <div class="footer-col" style="text-align:right">
      {('Tél : ' + co_tel + '<br>') if co_tel else ''}
      {('Email : ' + co_email) if co_email else ''}
    </div>
  </div>

</body>
</html>"""
        return HttpResponse(html_doc, content_type='text/html; charset=utf-8')

    @action(detail=True, methods=['post'])
    def issue(self, request, pk=None):
        facture = self.get_object()
        if facture.statut != 'draft':
            return Response({'detail': 'Seules les factures en brouillon peuvent être émises.'}, status=400)
        facture.statut = 'issued'
        facture.save(update_fields=['statut'])
        try:
            log_event(self.request, 'facture.issue', target=facture, metadata={'id': facture.id, 'numero': getattr(facture, 'numero', None)})
        except Exception:
            pass
        return Response({'detail': 'Facture émise'}, status=200)

    @action(detail=True, methods=['post'])
    def pay(self, request, pk=None):
        facture = self.get_object()
        if facture.statut not in ('issued', 'paid'):
            return Response({'detail': 'La facture doit être émise pour être payée.'}, status=400)
        facture.statut = 'paid'
        facture.save(update_fields=['statut'])
        try:
            log_event(self.request, 'facture.pay', target=facture, metadata={'id': facture.id, 'numero': getattr(facture, 'numero', None)})
        except Exception:
            pass
        return Response({'detail': 'Facture payée'}, status=200)

from django_filters.rest_framework import DjangoFilterBackend, FilterSet, filters

class StockMoveFilter(FilterSet):
    date_after = filters.DateTimeFilter(field_name='date', lookup_expr='gte')
    date_before = filters.DateTimeFilter(field_name='date', lookup_expr='lte')
    class Meta:
        model = StockMove
        fields = ['produit', 'source', 'warehouse']

class StockMoveViewSet(WarehouseRelatedTenantMixin, viewsets.ModelViewSet):
    queryset = StockMove.objects.all().select_related('produit','warehouse')
    serializer_class = StockMoveSerializer
    permission_classes = [IsAuthenticated]

    filter_backends = [DjangoFilterBackend]
    filterset_class = StockMoveFilter
    pagination_class = None

    def _entrepots(self, request):
        """Dépôts autorisés : ceux de l'entreprise connectée (+ sans entreprise) ; tous pour un superutilisateur."""
        from .securite_encaissements import company_connectee
        if request.user.is_superuser:
            return Warehouse.objects.all()
        return SystemConfig.warehouses_of(company_connectee(request))

    def perform_create(self, serializer):
        """Mouvement manuel : stock du dépôt + journal + total, tout ou rien (jamais de mouvement orphelin)."""
        from rest_framework.exceptions import ValidationError as DRFValidationError
        from django.core.exceptions import ValidationError as DjangoValidationError
        from .securite_encaissements import company_connectee
        from .stock_utils import appliquer_mouvement, depot_par_defaut, message_erreur
        data = serializer.validated_data
        w = data.get('warehouse') or depot_par_defaut(company_connectee(self.request))
        if w is None:
            raise DRFValidationError({'detail': 'Choisissez un dépôt'})
        if not self._entrepots(self.request).filter(pk=w.pk).exists():
            raise DRFValidationError({'detail': 'Dépôt introuvable'})
        if not data.get('delta'):
            raise DRFValidationError({'detail': 'La quantité doit être différente de 0'})
        try:
            obj = appliquer_mouvement(data['produit'], w, data['delta'], source=data.get('source') or 'AUTRE',
                                      note=data.get('note') or '', ref_id=data.get('ref_id') or '',
                                      user=self.request.user, date=data.get('date'))
        except DjangoValidationError as e:
            raise DRFValidationError({'detail': message_erreur(e)})
        serializer.instance = obj
        try:
            log_event(self.request, 'stockmove.create', target=obj, metadata={'id': obj.id, 'produit': obj.produit_id, 'warehouse': getattr(obj.warehouse, 'id', None), 'delta': obj.delta, 'source': obj.source, 'ref_id': obj.ref_id})
        except Exception:
            pass

    def perform_update(self, serializer):
        from .stock_utils import recalculer_quantite_produit
        obj = serializer.save()
        recalculer_quantite_produit(obj.produit)
        try:
            log_event(self.request, 'stockmove.update', target=obj, metadata={'id': obj.id})
        except Exception:
            pass

    def perform_destroy(self, instance):
        mid = instance.id
        prod = instance.produit_id
        wh = getattr(instance.warehouse, 'id', None)
        super().perform_destroy(instance)
        try:
            log_event(self.request, 'stockmove.delete', target=None, metadata={'id': mid, 'produit': prod, 'warehouse': wh})
        except Exception:
            pass

    def _sortie_depot(self, request, types_autorises, type_defaut, source_fixe=None):
        """Lecture commune des sorties (perte, échantillon, retour) : produit, quantité entière,
        type, dépôt de l'entreprise. Retourne (produit, qty, type, dépôt, None) ou (..., Response d'erreur)."""
        from django.core.exceptions import ValidationError as DjangoValidationError
        from .stock_utils import quantite_entiere, message_erreur
        try:
            produit_id = int(request.data.get('produit') or request.data.get('produit_id'))
        except (TypeError, ValueError):
            return None, None, None, None, Response({'detail': 'Choisissez un produit'}, status=400)
        try:
            qty = quantite_entiere(request.data.get('quantite') or request.data.get('qty') or 0)
        except DjangoValidationError as e:
            return None, None, None, None, Response({'detail': message_erreur(e)}, status=400)
        move_type = source_fixe or ((request.data.get('type') or '').upper() or type_defaut)
        if types_autorises and move_type not in types_autorises:
            return None, None, None, None, Response({'detail': f"Type invalide ({'|'.join(types_autorises)})"}, status=400)
        warehouse_id = request.data.get('warehouse') or request.data.get('warehouse_id')
        if not warehouse_id:
            return None, None, None, None, Response({'detail': 'Choisissez un dépôt'}, status=400)
        try:
            p = Produit.objects.get(pk=produit_id)
            w = self._entrepots(request).get(pk=int(warehouse_id))
        except (Produit.DoesNotExist, Warehouse.DoesNotExist, TypeError, ValueError):
            return None, None, None, None, Response({'detail': 'Produit ou dépôt introuvable'}, status=404)
        return p, qty, move_type, w, None

    @action(detail=False, methods=['post'])
    def transfer(self, request):
        """Transfert de stock entre dépôts.
        Body: { produit: id, quantite: entier > 0, from_warehouse: id, to_warehouse: id, note: str (opt) }
          ou  { lignes: [{produit, quantite}, ...], from_warehouse, to_warehouse, note } (plusieurs produits,
              même référence TRANS-<horodatage>, tout ou rien).
        Dépôts limités à l'entreprise de l'utilisateur (tous pour un superutilisateur).
        """
        from django.core.exceptions import ValidationError as DjangoValidationError
        from django.utils import timezone
        from .stock_utils import appliquer_mouvement, quantite_entiere, message_erreur
        brutes = request.data.get('lignes')
        if not brutes:
            brutes = [{'produit': request.data.get('produit') or request.data.get('produit_id'),
                       'quantite': request.data.get('quantite') or request.data.get('qty') or 0}]
        if not isinstance(brutes, (list, tuple)):
            return Response({'detail': 'Paramètres invalides'}, status=400)
        lignes = []
        for b in brutes:
            try:
                produit_id = int((b or {}).get('produit') or (b or {}).get('produit_id'))
            except (TypeError, ValueError, AttributeError):
                return Response({'detail': 'Choisissez un produit'}, status=400)
            try:
                qty = quantite_entiere(b.get('quantite') or b.get('qty') or 0)
            except DjangoValidationError as e:
                return Response({'detail': message_erreur(e)}, status=400)
            lignes.append((produit_id, qty))
        from_wh = request.data.get('from_warehouse') or request.data.get('from_wh')
        to_wh = request.data.get('to_warehouse') or request.data.get('to_wh')
        note = (request.data.get('note') or '').strip()
        if not from_wh or not to_wh:
            return Response({'detail': "Choisissez le dépôt de départ et le dépôt d'arrivée"}, status=400)
        if str(from_wh) == str(to_wh):
            return Response({'detail': "Le dépôt de départ et le dépôt d'arrivée doivent être différents"}, status=400)
        entrepots = self._entrepots(request)
        try:
            w_from = entrepots.get(pk=int(from_wh))
            w_to = entrepots.get(pk=int(to_wh))
        except (Warehouse.DoesNotExist, TypeError, ValueError):
            return Response({'detail': 'Dépôt introuvable'}, status=404)
        if not w_to.is_active:
            return Response({'detail': f"Le dépôt d'arrivée {w_to.name} est inactif"}, status=400)
        produits = {p.id: p for p in Produit.objects.filter(pk__in=[l[0] for l in lignes])}
        if len(produits) != len({l[0] for l in lignes}):
            return Response({'detail': 'Produit introuvable'}, status=404)
        ref = f"TRANS-{timezone.now().strftime('%Y%m%d%H%M%S%f')[:18]}"
        suffixe = f" | {note}" if note else ''
        out_move = in_move = None
        try:
            with transaction.atomic():
                for produit_id, qty in lignes:
                    p = produits[produit_id]
                    o = appliquer_mouvement(p, w_from, -qty, 'TRANS', ref_id=ref, user=request.user,
                                            note=f"Transfert sortie {w_from.code} -> {w_to.code}{suffixe}")
                    i = appliquer_mouvement(p, w_to, qty, 'TRANS', ref_id=ref, user=request.user,
                                            note=f"Transfert entrée {w_from.code} -> {w_to.code}{suffixe}")
                    out_move = out_move or o
                    in_move = in_move or i
        except DjangoValidationError as e:
            return Response({'detail': message_erreur(e)}, status=400)
        try:
            log_event(self.request, 'stockmove.transfer', target=None, metadata={
                'reference': ref, 'lignes': [{'produit': pid, 'qty': q} for pid, q in lignes],
                'from': w_from.id, 'to': w_to.id, 'note': note})
        except Exception:
            pass
        detail = 'Transfert enregistré' if len(lignes) == 1 else f"Transfert enregistré ({len(lignes)} produits)"
        return Response({'detail': detail, 'reference': ref, 'nb_produits': len(lignes),
                         'out': StockMoveSerializer(out_move).data, 'in': StockMoveSerializer(in_move).data}, status=201)

    @action(detail=False, methods=['post'], url_path='transfer-all')
    def transfer_all(self, request):
        """Transfert de TOUT le stock d'un entrepôt vers un autre, en une seule opération.

        Body : { from_warehouse: id, to_warehouse: id, note: str (opt), dry_run: bool (opt) }
        - dry_run=true : renvoie seulement la liste (produit, quantité) qui serait transférée
          (to_warehouse facultatif dans ce cas).
        - sinon : tout est transféré en UN SEUL BLOC (tout ou rien), avec une sortie et une
          entrée par produit dans le journal des mouvements, regroupées sous une même référence.
        Seuls les produits en quantité positive sont déplacés. Entrepôts limités à l'entreprise
        de l'utilisateur (ou sans entreprise).
        """
        from django.utils import timezone
        from .securite_encaissements import company_connectee
        from_wh = request.data.get('from_warehouse')
        to_wh = request.data.get('to_warehouse')
        note = (request.data.get('note') or '').strip()
        dry_run = str(request.data.get('dry_run', '')).lower() in ('1', 'true', 'yes', 'oui')
        if not from_wh or (not to_wh and not dry_run):
            return Response({'detail': "Choisissez l'entrepôt de départ et l'entrepôt d'arrivée"}, status=400)
        if to_wh and str(from_wh) == str(to_wh):
            return Response({'detail': "L'entrepôt de départ et l'entrepôt d'arrivée doivent être différents"}, status=400)
        entrepots = Warehouse.objects.all()
        if not request.user.is_superuser:
            entrepots = SystemConfig.warehouses_of(company_connectee(request))
        try:
            w_from = entrepots.get(pk=int(from_wh))
            w_to = entrepots.get(pk=int(to_wh)) if to_wh else None
        except (Warehouse.DoesNotExist, ValueError, TypeError):
            return Response({'detail': 'Entrepôt introuvable'}, status=404)
        if w_to is not None and not w_to.is_active:
            return Response({'detail': f"L'entrepôt d'arrivée {w_to.name} est inactif"}, status=400)

        def lignes_source(qs):
            return [{'produit': ps.produit_id, 'reference': ps.produit.reference,
                     'designation': ps.produit.designation, 'quantite': ps.quantity}
                    for ps in qs.select_related('produit').order_by('produit__designation')]

        sources = ProductStock.objects.filter(warehouse=w_from, quantity__gt=0)
        if dry_run:
            lignes = lignes_source(sources)
            return Response({'from': w_from.id, 'to': w_to.id if w_to else None, 'lignes': lignes,
                             'nb_produits': len(lignes), 'total_unites': sum(l['quantite'] for l in lignes)})

        ref = f"TRANSALL-{timezone.now().strftime('%Y%m%d%H%M%S')}"
        texte = f"Transfert complet {w_from.code} -> {w_to.code}" + (f" | {note}" if note else '')
        with transaction.atomic():
            stocks = list(sources.select_for_update().select_related('produit'))
            if not stocks:
                return Response({'detail': f"L'entrepôt {w_from.name} n'a aucun produit en stock"}, status=400)
            lignes = []
            for src in stocks:
                qty = src.quantity
                p = src.produit
                src.quantity = 0
                src.save(update_fields=['quantity'])
                dst, _ = ProductStock.objects.select_for_update().get_or_create(
                    produit=p, warehouse=w_to, defaults={'quantity': 0})
                dst.quantity += qty
                dst.save(update_fields=['quantity'])
                StockMove.objects.create(produit=p, warehouse=w_from, delta=-qty, source='TRANS', ref_id=ref,
                                         note='Sortie : ' + texte)
                StockMove.objects.create(produit=p, warehouse=w_to, delta=qty, source='TRANS', ref_id=ref,
                                         note='Entrée : ' + texte)
                # Total du produit = somme de ses entrepôts (comme le transfert d'un produit)
                from .stock_utils import recalculer_quantite_produit
                recalculer_quantite_produit(p)
                lignes.append({'produit': p.id, 'reference': p.reference, 'designation': p.designation, 'quantite': qty})
        try:
            log_event(self.request, 'stockmove.transfer_all', target=None,
                      metadata={'from': w_from.id, 'to': w_to.id, 'ref': ref, 'nb_produits': len(lignes), 'note': note})
        except Exception:
            pass
        return Response({'detail': f"{len(lignes)} produit(s) transféré(s) de {w_from.name} vers {w_to.name}",
                         'reference': ref, 'lignes': lignes, 'nb_produits': len(lignes),
                         'total_unites': sum(l['quantite'] for l in lignes)}, status=201)

    @action(detail=False, methods=['post'])
    def loss(self, request):
        """Perte / Casse / Expiration: sortie du stock.
        Body: { produit: id, quantite: >0, type: 'PERTE'|'CASSE'|'EXP', warehouse: id, note: str (opt) }
        """
        from django.core.exceptions import ValidationError as DjangoValidationError
        from .stock_utils import appliquer_mouvement, message_erreur
        p, qty, move_type, w, erreur = self._sortie_depot(request, ('PERTE', 'CASSE', 'EXP'), 'PERTE')
        if erreur is not None:
            return erreur
        try:
            move = appliquer_mouvement(p, w, -qty, move_type, note=request.data.get('note') or '', user=request.user)
        except DjangoValidationError as e:
            return Response({'detail': message_erreur(e)}, status=400)
        return Response({'detail': 'Sortie enregistrée', 'move': StockMoveSerializer(move).data}, status=201)

    @action(detail=False, methods=['post'])
    def outflow(self, request):
        """Échantillon / Don / Consommation interne: sortie sans vente.
        Body: { produit: id, quantite: entier > 0, type: 'SAMPLE'|'DON'|'CONS', warehouse: id, note: str (opt) }
        """
        from django.core.exceptions import ValidationError as DjangoValidationError
        from .stock_utils import appliquer_mouvement, message_erreur
        p, qty, move_type, w, erreur = self._sortie_depot(request, ('SAMPLE', 'DON', 'CONS'), 'SAMPLE')
        if erreur is not None:
            return erreur
        try:
            move = appliquer_mouvement(p, w, -qty, move_type, note=request.data.get('note') or '', user=request.user)
        except DjangoValidationError as e:
            return Response({'detail': message_erreur(e)}, status=400)
        return Response({'detail': 'Sortie enregistrée', 'move': StockMoveSerializer(move).data}, status=201)

    @action(detail=False, methods=['post'])
    def return_supplier(self, request):
        """Retour fournisseur: retour de produit défectueux ou non conforme au fournisseur.
        Body: { produit: id, quantite: >0, fournisseur: id, warehouse: id, reason: str, note: str (opt), date: str (opt) }
        """
        from django.core.exceptions import ValidationError as DjangoValidationError
        from .stock_utils import appliquer_mouvement, message_erreur
        fournisseur_id = request.data.get('fournisseur') or request.data.get('fournisseur_id')
        reason = request.data.get('reason') or ''
        note = request.data.get('note') or ''
        date_str = request.data.get('date')
        if not fournisseur_id:
            return Response({'detail': 'Choisissez un fournisseur'}, status=400)
        if not reason:
            return Response({'detail': 'Indiquez le motif du retour'}, status=400)

        p, qty, _type, w, erreur = self._sortie_depot(request, None, 'RETOUR', source_fixe='RETOUR')
        if erreur is not None:
            return erreur
        try:
            f = Fournisseur.objects.get(pk=int(fournisseur_id))
        except (Fournisseur.DoesNotExist, TypeError, ValueError):
            return Response({'detail': 'Fournisseur introuvable'}, status=404)

        try:
            move = appliquer_mouvement(p, w, -qty, 'RETOUR', ref_id=f'RETOUR-F{f.id}', note=note,
                                       user=request.user, date=date_str or None)
        except DjangoValidationError as e:
            return Response({'detail': message_erreur(e)}, status=400)

        try:
            log_event(request, 'mouvement.return', target=p, metadata={
                'produit': p.id,
                'fournisseur': f.id,
                'fournisseur_libelle': f.libelle,
                'quantite': qty,
                'reason': reason,
                'warehouse': w.id
            })
        except Exception:
            pass

        return Response({
            'detail': 'Retour fournisseur enregistré',
            'move': StockMoveSerializer(move).data,
            'fournisseur': f.libelle
        }, status=201)

class InventorySessionViewSet(TenantFilterMixin, viewsets.ModelViewSet):
    queryset = InventorySession.objects.all().order_by('-date')
    permission_classes = [IsAuthenticated]
    serializer_class = InventorySessionSerializer

    def perform_create(self, serializer):
        # Numérotation automatique INV-<YEAR>-NNNN si absente
        from django.utils import timezone
        from .models import InventorySession
        numero = serializer.validated_data.get('numero')
        if not numero or not str(numero).strip():
            year = timezone.now().year
            prefix = f"INV-{year}-"
            last = InventorySession.objects.filter(numero__startswith=prefix).order_by('-numero').first()
            seq = 1
            if last:
                try:
                    seq = int(str(last.numero).split('-')[-1]) + 1
                except Exception:
                    seq = 1
            numero = f"{prefix}{seq:04d}"
        # Date absente -> aujourd'hui (une date-heure dans un champ date provoquait une erreur 500)
        extra = {}
        if not serializer.validated_data.get('date'):
            extra['date'] = timezone.localdate()
        # Dépôt inventorié : celui choisi (s'il appartient à l'entreprise), sinon le dépôt par défaut
        from rest_framework.exceptions import ValidationError as DRFValidationError
        from .securite_encaissements import company_connectee
        from .stock_utils import depot_par_defaut
        company = company_connectee(self.request)
        w = serializer.validated_data.get('warehouse')
        if w is not None:
            if not self.request.user.is_superuser and not SystemConfig.warehouses_of(company).filter(pk=w.pk).exists():
                raise DRFValidationError({'detail': 'Dépôt introuvable'})
        else:
            extra['warehouse'] = depot_par_defaut(company)
        obj = serializer.save(created_by=self.request.user, numero=numero, **extra)
        try:
            log_event(self.request, 'inventorysession.create', target=obj, metadata={'id': obj.id, 'numero': obj.numero})
        except Exception:
            pass

    def perform_update(self, serializer):
        obj = serializer.save()
        try:
            log_event(self.request, 'inventorysession.update', target=obj, metadata={'id': obj.id})
        except Exception:
            pass

    def perform_destroy(self, instance):
        mid = instance.id
        super().perform_destroy(instance)
        try:
            log_event(self.request, 'inventorysession.delete', target=None, metadata={'id': mid})
        except Exception:
            pass

    @action(detail=True, methods=['post'])
    def validate(self, request, pk=None):
        session = self.get_object()
        if session.statut not in ('draft', 'in_progress'):
            return Response({'detail': 'Seules les sessions en brouillon ou en cours peuvent être validées.'}, status=400)
        
        # Vérifier que tous les produits ont été comptés.
        # (Avant : lecture de session.missing_products_count, attribut inexistant ->
        #  AttributeError -> erreur 500 des que la validation etait incomplete.)
        session.update_completion_percentage()
        if not session.can_be_validated():
            manquants = session.get_missing_products().select_related('produit')
            nb_manquants = manquants.count()
            if session.total_products == 0:
                detail = "Aucun produit n'a été compté : saisissez au moins un comptage avant de valider."
            else:
                detail = (f"Validation impossible : {nb_manquants} produit(s) de la session ne sont pas encore comptés. "
                          "Comptez-les ou retirez-les, puis validez.")
            return Response({
                'detail': detail,
                'completion_percentage': float(session.completion_percentage or 0),
                'total_products': session.total_products,
                'completed_products': session.completed_products,
                'missing_products': nb_manquants,
                'missing_products_list': [
                    {'produit_id': l.produit_id, 'reference': l.produit.reference, 'designation': l.produit.designation}
                    for l in manquants[:50]
                ],
            }, status=400)

        # Le stock DU DÉPÔT inventorié devient la quantité comptée : écart = compté - stock actuel
        # du dépôt, appliqué via la règle unique (ProductStock + journal + total produit).
        # Atomique : une erreur en cours de route n'applique aucun ajustement partiel.
        from django.core.exceptions import ValidationError as DjangoValidationError
        from .stock_utils import appliquer_mouvement, stock_depot, message_erreur
        w = session.warehouse or SystemConfig.ensure_default_warehouse(session.company)
        try:
            with transaction.atomic():
                for l in session.lignes.select_related('produit'):
                    if l.counted_qty is None:
                        continue
                    delta = l.counted_qty - stock_depot(l.produit, w)
                    appliquer_mouvement(l.produit, w, delta, 'INV', ref_id=str(session.id), user=request.user,
                                        note=f'Inventaire {session.numero} ({w.code})')
                session.warehouse = w
                session.statut = 'validated'
                session.validated_by = request.user
                session.save(update_fields=['warehouse', 'statut', 'validated_by'])
        except DjangoValidationError as e:
            return Response({'detail': message_erreur(e)}, status=400)
        return Response({'detail': f'Inventaire validé : stock du dépôt {w.name} mis à jour'}, status=200)

    # ------------------------------------------------------------------
    # Feuille de comptage, saisie en masse, export
    # ------------------------------------------------------------------
    @staticmethod
    def _bool_param(value):
        return str(value or '').strip().lower() in ('1', 'true', 'oui', 'yes', 'on')

    @action(detail=True, methods=['get'])
    def liste_comptage(self, request, pk=None):
        """Liste ordonnee et numerotee des produits a compter (sans quantite theorique).
        Meme liste et memes numeros que la feuille de comptage imprimee.
        Params : categorie=<id>, restants=1"""
        from .inventaire_utils import construire_liste_comptage
        session = self.get_object()
        elements = construire_liste_comptage(
            session, request,
            categorie_id=request.query_params.get('categorie') or None,
            restants=self._bool_param(request.query_params.get('restants')))
        return Response({
            'session': {'id': session.id, 'numero': session.numero, 'statut': session.statut,
                        'modifiable': session.statut in ('draft', 'in_progress')},
            'total': len(elements),
            'comptes': sum(1 for e in elements if e['counted_qty'] is not None),
            'lignes': elements,
        })

    @action(detail=True, methods=['get'])
    def feuille_comptage(self, request, pk=None):
        """Feuille de comptage imprimable (HTML A4), SANS quantite theorique.
        Params : categorie=<id>, restants=1"""
        from django.template.loader import render_to_string
        from django.utils import timezone
        from .inventaire_utils import construire_liste_comptage, grouper_par_categorie
        session = self.get_object()
        categorie_id = request.query_params.get('categorie') or None
        restants = self._bool_param(request.query_params.get('restants'))
        elements = construire_liste_comptage(session, request, categorie_id=categorie_id, restants=restants)
        categorie_nom = ''
        if categorie_id:
            cat = Categorie.objects.filter(pk=categorie_id).first() if str(categorie_id).isdigit() else None
            categorie_nom = cat.get_full_path() if cat else ''
        company = getattr(request, 'company', None) or session.company
        html = render_to_string('frontoffice/print/feuille_comptage.html', {
            'session': session,
            'groupes': grouper_par_categorie(elements),
            'total': len(elements),
            'restants': restants,
            'categorie_id': categorie_id if categorie_nom else '',
            'categorie_nom': categorie_nom,
            'societe': company.name if company else '',
            'edite_le': timezone.localtime(),
            'edite_par': request.user.get_full_name() or request.user.username,
        })
        return HttpResponse(html, content_type='text/html; charset=utf-8')

    @action(detail=True, methods=['post'])
    def saisie_masse(self, request, pk=None):
        """Saisie / ressaisie en masse des quantites comptees.
        Corps : {"lignes": [{"produit_id"|"reference"|"code_barre": ..., "counted_qty": 12}, ...]}
        counted_qty null remet la ligne a « non compte ». Les lignes valides sont
        enregistrees, les lignes en erreur sont renvoyees dans `rapport.erreurs`."""
        from .inventaire_utils import saisir_en_masse
        session = self.get_object()
        if session.statut not in ('draft', 'in_progress'):
            return Response({'detail': 'Cette session ne peut plus être modifiée.'}, status=400)
        entrees = request.data.get('lignes') if isinstance(request.data, dict) else None
        if not isinstance(entrees, list) or not entrees:
            return Response({'detail': 'Aucune ligne à enregistrer (champ « lignes » vide).'}, status=400)
        if len(entrees) > 5000:
            return Response({'detail': 'Trop de lignes en une seule fois (5000 maximum).'}, status=400)

        rapport = saisir_en_masse(session, entrees, request)
        session.refresh_from_db()
        try:
            log_event(self.request, 'inventorysession.saisie_masse', target=session,
                      metadata={k: (len(v) if isinstance(v, list) else v) for k, v in rapport.items()})
        except Exception:
            pass
        return Response({
            'detail': 'Saisie enregistrée',
            'rapport': rapport,
            'session': self.get_serializer(session).data,
        })

    @action(detail=True, methods=['get'])
    def export(self, request, pk=None):
        """Export Excel d'une session d'inventaire (theorique, compte, ecart).
        NB : pas de parametre `format`, reserve par DRF (negociation de contenu)."""
        from .inventaire_utils import exporter_session_excel
        session = self.get_object()
        buffer = exporter_session_excel(session, request)
        nom = ''.join(c if c.isalnum() or c in '-_' else '_' for c in str(session.numero))
        response = HttpResponse(
            buffer.getvalue(),
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        response['Content-Disposition'] = f'attachment; filename="inventaire_{nom}.xlsx"'
        try:
            log_event(self.request, 'inventorysession.export', target=session, metadata={'id': session.id})
        except Exception:
            pass
        return response

    @action(detail=True, methods=['post'])
    def save_progress(self, request, pk=None):
        """Sauvegarder le progrès de l'inventaire sans valider"""
        session = self.get_object()
        if session.statut not in ('draft', 'in_progress'):
            return Response({'detail': 'Cette session ne peut plus être modifiée.'}, status=400)
        
        # Mettre à jour le statut en 'in_progress' si c'était en 'draft'
        if session.statut == 'draft':
            session.statut = 'in_progress'
            session.save(update_fields=['statut'])
        
        return Response({
            'detail': 'Progrès sauvegardé',
            'completion_percentage': session.completion_percentage,
            'completed_products': session.completed_products,
            'total_products': session.total_products
        })

    @action(detail=True, methods=['post'])
    def update_line(self, request, pk=None):
        """Mettre à jour une ligne d'inventaire (accepte line_id OU produit_id)"""
        session = self.get_object()
        if session.statut not in ('draft', 'in_progress'):
            return Response({'detail': 'Cette session ne peut plus être modifiée.'}, status=400)

        line_id = request.data.get('line_id')
        produit_id = request.data.get('produit_id')
        counted_qty = request.data.get('counted_qty')

        if counted_qty is None:
            return Response({'detail': 'counted_qty est requis'}, status=400)

        try:
            counted_qty = int(counted_qty)
            if counted_qty < 0:
                return Response({'detail': 'La quantité ne peut pas être négative'}, status=400)
        except (ValueError, TypeError):
            return Response({'detail': 'Quantité invalide'}, status=400)

        # Méthode 1: Mise à jour par line_id
        if line_id:
            try:
                line = session.lignes.get(id=line_id)
                line.counted_qty = counted_qty
                line.counted_by = request.user
                line.save()

                session.update_completion_percentage()

                return Response({
                    'detail': 'Ligne mise à jour',
                    'completion_percentage': session.completion_percentage,
                    'variance': line.get_variance(),
                    'line': InventoryLineSerializer(line).data
                })
            except InventoryLine.DoesNotExist:
                return Response({'detail': 'Ligne d\'inventaire non trouvée'}, status=404)

        # Méthode 2: Mise à jour/création par produit_id
        elif produit_id:
            try:
                produit = Produit.objects.get(id=produit_id)
            except Produit.DoesNotExist:
                return Response({'detail': 'Produit non trouvé'}, status=404)

            # Chercher si la ligne existe déjà
            from .models import InventoryLine
            line = InventoryLine.objects.filter(session=session, produit=produit).first()

            if line:
                # Mise à jour
                line.counted_qty = counted_qty
                line.counted_by = request.user
                from django.utils import timezone
                line.counted_at = timezone.now()
                line.save()
            else:
                # Création
                from django.utils import timezone
                from .stock_utils import stock_depot
                line = InventoryLine.objects.create(
                    session=session,
                    produit=produit,
                    # théorique = stock du dépôt inventorié (total produit si aucun dépôt)
                    snapshot_qty=(stock_depot(produit, session.warehouse) if session.warehouse_id else produit.quantite),
                    counted_qty=counted_qty,
                    counted_by=request.user,
                    counted_at=timezone.now()
                )

            # Mettre à jour la progression de la session
            session.update_completion_percentage()

            # Recharger la session avec toutes les lignes
            session.refresh_from_db()
            serializer = self.get_serializer(session)

            # Log l'événement
            try:
                log_event(
                    actor=request.user,
                    action='inventoryline.update',
                    target_model='InventoryLine',
                    target_id=line.id,
                    target_repr=f'{session.numero} - {produit.designation}',
                    metadata={'produit_id': produit_id, 'counted_qty': counted_qty},
                    request=request
                )
            except Exception:
                pass

            return Response(serializer.data)

        else:
            return Response({'detail': 'line_id ou produit_id est requis'}, status=400)

    @action(detail=False)
    def in_progress(self, request):
        """Retourner les sessions d'inventaire en cours"""
        sessions = self.queryset.filter(statut='in_progress')
        serializer = self.get_serializer(sessions, many=True)
        return Response(serializer.data)

    @action(detail=True, methods=['get'])
    def progress_report(self, request, pk=None):
        """Rapport détaillé du progrès de l'inventaire"""
        session = self.get_object()
        missing_products = session.get_missing_products()
        
        return Response({
            'session_info': self.get_serializer(session).data,
            'missing_products': InventoryLineSerializer(missing_products, many=True).data,
            'summary': {
                'total_products': session.total_products,
                'completed_products': session.completed_products,
                'completion_percentage': session.completion_percentage,
                'can_be_validated': session.can_be_validated()
            }
        })

from django.contrib.auth.models import User, Group, Permission
from rest_framework.permissions import IsAuthenticated, IsAdminUser

class UserViewSet(viewsets.ModelViewSet):
    queryset = User.objects.all().order_by('username')
    serializer_class = UserSerializer
    permission_classes = [IsAuthenticated, IsAdminUser]

class CompanyViewSet(viewsets.ModelViewSet):
    """ViewSet pour gérer les entreprises/organisations"""
    queryset = Company.objects.all().order_by('name')
    serializer_class = CompanySerializer
    permission_classes = [IsAuthenticated, IsAdminUser]

class UserProfileViewSet(viewsets.ModelViewSet):
    """ViewSet pour gérer les profils utilisateurs"""
    queryset = UserProfile.objects.all().select_related('user', 'company')
    serializer_class = UserProfileSerializer
    permission_classes = [IsAuthenticated, IsAdminUser]

class GroupViewSet(viewsets.ModelViewSet):
    queryset = Group.objects.all().order_by('name')
    serializer_class = GroupSerializer
    permission_classes = [IsAuthenticated, IsAdminUser]


# ==========================================
# VIEWSET VISITES CLIENTS
# ==========================================

class VisiteClientViewSet(viewsets.ModelViewSet):
    """ViewSet pour les visites clients"""
    from .distribution_models import VisiteClient
    from .serializers import VisiteClientSerializer

    queryset = VisiteClient.objects.all().select_related('client', 'livreur', 'tournee')
    serializer_class = VisiteClientSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        """Filtrer les visites par company ou par livreur connecté"""
        from .distribution_models import VisiteClient, LivreurDistribution

        queryset = VisiteClient.objects.all().select_related('client', 'livreur', 'tournee')

        # Si l'utilisateur a une company, filtrer par company
        if hasattr(self.request, 'company') and self.request.company:
            queryset = queryset.filter(company=self.request.company)
        else:
            # Utilisateur mobile (livreur) - ne voir que ses propres visites
            try:
                livreur = LivreurDistribution.objects.get(user=self.request.user)
                queryset = queryset.filter(livreur=livreur)
            except LivreurDistribution.DoesNotExist:
                return queryset.none()

        # Filtres optionnels
        date_visite = self.request.query_params.get('date')
        client_id = self.request.query_params.get('client')
        livreur_id = self.request.query_params.get('livreur')
        resultat = self.request.query_params.get('resultat')
        search = self.request.query_params.get('search')

        if date_visite:
            queryset = queryset.filter(date_visite=date_visite)
        if client_id:
            queryset = queryset.filter(client_id=client_id)
        if livreur_id:
            queryset = queryset.filter(livreur_id=livreur_id)
        if resultat:
            queryset = queryset.filter(resultat=resultat)
        if search:
            from django.db.models import Q
            queryset = queryset.filter(
                Q(client__nom__icontains=search) |
                Q(client__prenom__icontains=search) |
                Q(client__adresse__icontains=search)
            )

        return queryset.order_by('-date_visite', '-heure_visite')

    def perform_create(self, serializer):
        """Assigner automatiquement le livreur connecté"""
        from .distribution_models import LivreurDistribution

        # Récupérer le livreur connecté
        try:
            livreur = LivreurDistribution.objects.get(user=self.request.user)
        except LivreurDistribution.DoesNotExist:
            livreur = None

        # Assigner la company
        company = None
        if hasattr(self.request, 'company') and self.request.company:
            company = self.request.company
        elif serializer.validated_data.get('client'):
            company = serializer.validated_data['client'].company

        serializer.save(livreur=livreur, company=company)

    @action(detail=False, methods=['get'])
    def aujourd_hui(self, request):
        """Retourne les visites d'aujourd'hui"""
        from datetime import date
        visites = self.get_queryset().filter(date_visite=date.today())
        serializer = self.get_serializer(visites, many=True)
        return Response(serializer.data)

    @action(detail=False, methods=['get'])
    def stats(self, request):
        """Statistiques des visites"""
        from datetime import date
        from .distribution_models import VisiteClient

        date_jour = request.query_params.get('date', date.today())

        # Récupérer la company si disponible
        company = getattr(request, 'company', None)

        stats = VisiteClient.stats_visites_jour(date_jour, company=company)
        return Response(stats)

    @action(detail=False, methods=['post'])
    def sync_batch(self, request):
        """Synchroniser plusieurs visites en une seule requête"""
        from .distribution_models import VisiteClient, LivreurDistribution
        from django.utils import timezone

        visites_data = request.data.get('visites', [])
        created = []
        errors = []

        # Récupérer le livreur connecté
        try:
            livreur = LivreurDistribution.objects.get(user=request.user)
        except LivreurDistribution.DoesNotExist:
            return Response({'error': 'Livreur non trouvé'}, status=400)

        from .distribution_models import ArretTourneeMobile

        for visite_data in visites_data:
            app_id = visite_data.get('app_id')

            # Vérifier si la visite existe déjà (basé sur app_id)
            if app_id and VisiteClient.objects.filter(app_id=app_id).exists():
                continue  # Skip, déjà synchronisée

            try:
                tournee_id = visite_data.get('tournee_id')
                client_id = visite_data.get('client_id')
                resultat = visite_data.get('resultat', 'vente')

                visite = VisiteClient.objects.create(
                    client_id=client_id,
                    livreur=livreur,
                    tournee_id=tournee_id,
                    date_visite=visite_data.get('date_visite', timezone.now().date()),
                    heure_visite=visite_data.get('heure_visite', timezone.now()),
                    latitude=visite_data.get('latitude'),
                    longitude=visite_data.get('longitude'),
                    resultat=resultat,
                    notes=visite_data.get('notes', ''),
                    app_id=app_id,
                    synced_at=timezone.now(),
                    company=livreur.entrepot.company if livreur.entrepot else None
                )
                created.append(visite.id)

                # Mettre à jour le statut de l'arrêt correspondant dans la tournée
                if tournee_id and client_id:
                    try:
                        print(f"[SYNC] Recherche arrêt: tournee_id={tournee_id}, client_id={client_id}")

                        # Essayer avec client_id direct d'abord
                        arret = ArretTourneeMobile.objects.filter(
                            tournee_id=tournee_id,
                            client_id=client_id
                        ).first()

                        # Si pas trouvé, essayer avec le client_id comme string
                        if not arret:
                            arret = ArretTourneeMobile.objects.filter(
                                tournee_id=tournee_id,
                                client__id=client_id
                            ).first()

                        if arret:
                            print(f"[SYNC] Arrêt trouvé: id={arret.id}, statut actuel={arret.statut}")
                            if arret.statut == 'en_attente':
                                # Mapper le résultat de la visite vers le statut de l'arrêt
                                if resultat in ['vente', 'commande', 'paiement']:
                                    arret.statut = 'livre'
                                elif resultat == 'absent':
                                    arret.statut = 'echec'
                                    arret.motif_echec = 'Client absent'
                                elif resultat == 'refuse':
                                    arret.statut = 'echec'
                                    arret.motif_echec = 'Refus client'
                                else:
                                    arret.statut = 'livre'

                                arret.heure_arrivee = visite_data.get('heure_visite', timezone.now())
                                arret.latitude = visite_data.get('latitude')
                                arret.longitude = visite_data.get('longitude')
                                arret.save()
                                print(f"[SYNC] Arrêt mis à jour: nouveau statut={arret.statut}")
                            else:
                                print(f"[SYNC] Arrêt déjà traité: statut={arret.statut}")
                        else:
                            # Lister les arrêts de la tournée pour debug
                            arrets_tournee = ArretTourneeMobile.objects.filter(tournee_id=tournee_id).values('id', 'client_id', 'client_nom')
                            print(f"[SYNC] Arrêt non trouvé. Arrêts de la tournée {tournee_id}: {list(arrets_tournee)}")
                    except Exception as arret_error:
                        print(f"Erreur mise à jour arrêt: {arret_error}")

            except Exception as e:
                errors.append({'app_id': app_id, 'error': str(e)})

        return Response({
            'created': len(created),
            'created_ids': created,
            'errors': errors
        })

class PermissionViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Permission.objects.select_related('content_type').all().order_by('content_type__app_label', 'codename')
    serializer_class = PermissionSerializer
    permission_classes = [IsAuthenticated, IsAdminUser]


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def my_permissions(request):
    """
    Retourne les permissions de l'utilisateur connecté.
    Utilisé par le frontend pour afficher/cacher des éléments UI.
    """
    user = request.user

    # Récupérer toutes les permissions de l'utilisateur
    # (via ses groupes + permissions directes)
    if user.is_superuser:
        # Les superusers ont toutes les permissions
        all_perms = Permission.objects.all()
        perm_codenames = list(all_perms.values_list('codename', flat=True))
    else:
        # Permissions via groupes
        group_perms = Permission.objects.filter(group__user=user)
        # Permissions directes
        user_perms = user.user_permissions.all()
        # Combiner
        all_perms = (group_perms | user_perms).distinct()
        perm_codenames = list(all_perms.values_list('codename', flat=True))

    # Retourner aussi quelques infos utiles sur l'utilisateur
    return Response({
        'user_id': user.id,
        'username': user.username,
        'is_staff': user.is_staff,
        'is_superuser': user.is_superuser,
        'permissions': perm_codenames,
        'groups': list(user.groups.values_list('name', flat=True))
    })


from .models import AuditLog
from .serializers import AuditLogSerializer

class AuditLogViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = AuditLog.objects.select_related('actor')
    serializer_class = AuditLogSerializer
    permission_classes = [IsAuthenticated, IsAdminUser]

class CountViewSet(APIView):
    permission_classes = [IsAuthenticated]
    def get(self, request, format=None):
        try:
            from django.db.models import Sum, Count, Q
            from django.utils import timezone
            from datetime import timedelta, datetime
            
            # Compteurs de base
            Produit_count = Produit.objects.filter(is_active=True).count()
            Client_count = Client.objects.all().count()
            Fournisseur_count = Fournisseur.objects.all().count()
            Achat_count = Achat.objects.all().count()
            Vente_count = Vente.objects.filter(statut='completed').count()
            
            # Statistiques de stock
            produits_stock_bas = Produit.objects.filter(is_active=True, quantite__lte=F('seuil_alerte')).count()
            produits_stock_critique = Produit.objects.filter(is_active=True, quantite__lte=F('seuil_critique')).count()
            produits_rupture = Produit.objects.filter(is_active=True, quantite__lte=0).count()
            
            # Chiffre d'affaires
            ca_total = Vente.objects.filter(statut='completed').aggregate(
                total=Sum('total_ttc')
            )['total'] or 0
            
            # CA ce mois
            now = timezone.now()
            debut_mois = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
            ca_mois = Vente.objects.filter(
                statut='completed',
                date_vente__gte=debut_mois
            ).aggregate(total=Sum('total_ttc'))['total'] or 0
            
            # Ventes aujourd'hui
            aujourd_hui = now.date()
            ventes_aujourd_hui = Vente.objects.filter(
                statut='completed',
                date_vente__date=aujourd_hui
            ).count()

            # Récupérer la devise par défaut
            default_currency = Currency.get_default(SystemConfig.company_of_user(request.user))
            currency_symbol = default_currency.symbol if default_currency else ''

            content = {
                'produits_count': Produit_count,
                'clients_count': Client_count,
                'fournisseurs_count': Fournisseur_count,
                'achats_count': Achat_count,
                'ventes_count': Vente_count,
                'ventes_aujourd_hui': ventes_aujourd_hui,
                'ca_total': float(ca_total),
                'ca_mois': float(ca_mois),
                'produits_stock_bas': produits_stock_bas,
                'produits_stock_critique': produits_stock_critique,
                'produits_rupture': produits_rupture,
                'currency_symbol': currency_symbol
            }
            return Response(content)
        except Exception as e:
            logger.exception('CountViewSet failed: %s', e)
            return Response({'error': str(e)}, status=500)

class StatisticsChartsViewSet(APIView):
    permission_classes = [IsAuthenticated]
    def get(self, request, format=None):
        try:
            from django.db.models import Sum, Count, Q
            from django.utils import timezone
            from datetime import timedelta, datetime
            import calendar
            
            now = timezone.now()
            # Données de l'entreprise de l'utilisateur (+ anciennes données sans entreprise)
            from .tenant import filtrer
            ventes_ent = filtrer(Vente.objects.all(), request)
            lignes_ent = filtrer(LigneVente.objects.all(), request, 'vente__company')
            produits_ent = filtrer(Produit.objects.all(), request)
            mouvements_ent = filtrer(StockMove.objects.all(), request, 'produit__company')
            
            # Ventes par mois (12 derniers mois)
            ventes_par_mois = []
            mois_labels = []
            for i in range(11, -1, -1):
                date = now - timedelta(days=30*i)
                debut_mois = date.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
                if i == 0:
                    fin_mois = now
                else:
                    fin_mois = (debut_mois + timedelta(days=32)).replace(day=1) - timedelta(seconds=1)
                
                ventes_mois = ventes_ent.filter(
                    statut='completed',
                    date_vente__gte=debut_mois,
                    date_vente__lte=fin_mois
                ).aggregate(
                    count=Count('id'),
                    total=Sum('total_ttc')
                )
                
                ventes_par_mois.append({
                    'mois': calendar.month_name[debut_mois.month][:3],
                    'ventes': ventes_mois['count'] or 0,
                    'ca': float(ventes_mois['total'] or 0)
                })
                mois_labels.append(calendar.month_name[debut_mois.month][:3])
            
            # Top 5 produits les plus vendus
            from django.db.models import Sum
            top_produits = lignes_ent.filter(
                vente__statut='completed'
            ).values(
                'produit__designation',
                'produit__reference'
            ).annotate(
                total_vendu=Sum('quantite')
            ).order_by('-total_vendu')[:5]
            
            # Répartition des ventes par catégorie
            ventes_par_categorie_qs = lignes_ent.filter(
                vente__statut='completed'
            ).values(
                'produit__categorie__nom'
            ).annotate(
                total_ventes=Sum('quantite'),
                ca_categorie=Sum('prixU_snapshot')
            ).order_by('-total_ventes')[:10]
            ventes_par_categorie = []
            for row in ventes_par_categorie_qs:
                ventes_par_categorie.append({
                    'produit__categorie__nom': row.get('produit__categorie__nom'),
                    'total_ventes': row.get('total_ventes') or 0,
                    'ca_categorie': float(row.get('ca_categorie') or 0)
                })
            
            # Évolution du stock (mouvements des 30 derniers jours)
            trente_jours = now - timedelta(days=30)
            mouvements_stock = []
            # Une seule requête groupée par jour (avant : 60 requêtes)
            from django.db.models.functions import TruncDate
            par_jour = {}
            for row in (mouvements_ent.filter(date__gte=now - timedelta(days=30))
                        .annotate(jour=TruncDate('date')).values('jour')
                        .annotate(entrees=Sum('delta', filter=Q(delta__gt=0)),
                                  sorties=Sum('delta', filter=Q(delta__lt=0)))):
                par_jour[row['jour']] = row
            for i in range(30):
                date = (now - timedelta(days=29-i)).date()
                row = par_jour.get(date) or {}
                entrees = row.get('entrees') or 0
                sorties = abs(row.get('sorties') or 0)

                mouvements_stock.append({
                    'date': date.strftime('%d/%m'),
                    'entrees': entrees,
                    'sorties': sorties
                })
            
            # Statut des stocks
            stock_status = {
                'normal': produits_ent.filter(
                    quantite__gt=F('seuil_alerte'),
                    is_active=True
                ).count(),
                'alerte': produits_ent.filter(
                    quantite__lte=F('seuil_alerte'),
                    quantite__gt=F('seuil_critique'),
                    is_active=True
                ).count(),
                'critique': produits_ent.filter(
                    quantite__lte=F('seuil_critique'),
                    quantite__gt=0,
                    is_active=True
                ).count(),
                'rupture': produits_ent.filter(
                    quantite__lte=0,
                    is_active=True
                ).count()
            }
            
            # Ventes par type de paiement
            ventes_paiement_qs = ventes_ent.filter(
                statut='completed'
            ).values('type_paiement').annotate(
                count=Count('id'),
                total=Sum('total_ttc')
            ).order_by('-count')
            ventes_paiement = []
            for row in ventes_paiement_qs:
                ventes_paiement.append({
                    'type_paiement': row.get('type_paiement'),
                    'count': row.get('count') or 0,
                    'total': float(row.get('total') or 0)
                })

            # Clients avec reste à payer
            clients_reste = []
            # Récupérer toutes les ventes non entièrement payées
            ventes_impayees = ventes_ent.filter(
                statut='completed'
            ).select_related('client').prefetch_related('paiements')   # pas de requête par vente

            clients_dict = {}
            for vente in ventes_impayees:
                reste = vente.get_reste_a_payer()
                if reste > 0:
                    client_id = vente.client.id if vente.client else None
                    client_nom = vente.client.nom if vente.client else "Client inconnu"

                    if client_id not in clients_dict:
                        clients_dict[client_id] = {
                            'client_id': client_id,
                            'client_nom': client_nom,
                            'reste_total': 0,
                            'nb_ventes': 0
                        }

                    clients_dict[client_id]['reste_total'] += float(reste)
                    clients_dict[client_id]['nb_ventes'] += 1

            # Convertir en liste et trier par montant restant décroissant
            clients_reste = sorted(
                clients_dict.values(),
                key=lambda x: x['reste_total'],
                reverse=True
            )

            # Récupérer la devise par défaut
            default_currency = Currency.get_default(SystemConfig.company_of_user(request.user))
            currency_symbol = default_currency.symbol if default_currency else ''

            return Response({
                'ventes_par_mois': ventes_par_mois,
                'top_produits': list(top_produits),
                'ventes_par_categorie': ventes_par_categorie,
                'mouvements_stock': mouvements_stock,
                'stock_status': stock_status,
                'ventes_paiement': ventes_paiement,
                'clients_reste_payer': clients_reste,
                'currency_symbol': currency_symbol
            })
        except Exception as e:
            logger.exception('StatisticsChartsViewSet failed: %s', e)
            return Response({
                'ventes_par_mois': [],
                'top_produits': [],
                'ventes_par_categorie': [],
                'mouvements_stock': [],
                'stock_status': {'normal':0,'alerte':0,'critique':0,'rupture':0},
                'ventes_paiement': [],
                'clients_reste_payer': []
            })

class AlertsView(APIView):
    """Aggregate alerts for stock levels: rupture, critical, low."""
    permission_classes = [IsAuthenticated]
    def get(self, request, format=None):
        limit = int(request.GET.get('limit', 5))
        # Pas d'alerte pour les produits supprimés (désactivés)
        actifs = Produit.objects.filter(is_active=True)
        low_qs = actifs.filter(quantite__lte=F('seuil_alerte'), quantite__gt=F('seuil_critique')).order_by('quantite')
        critical_qs = actifs.filter(quantite__lte=F('seuil_critique'), quantite__gt=0).order_by('quantite')
        rupture_qs = actifs.filter(quantite__lte=0).order_by('quantite')
        def map_items(qs, level):
            items = []
            for p in qs[:limit]:
                items.append({
                    'id': p.id,
                    'reference': getattr(p, 'reference', ''),
                    'designation': getattr(p, 'designation', ''),
                    'quantite': p.quantite,
                    'seuil_alerte': p.seuil_alerte,
                    'seuil_critique': p.seuil_critique,
                    'level': level
                })
            return items
        data = {
            'counts': {
                'rupture': rupture_qs.count(),
                'critique': critical_qs.count(),
                'bas': low_qs.count(),
                'total': rupture_qs.count() + critical_qs.count() + low_qs.count(),
            },
            'items': map_items(rupture_qs, 'rupture') + map_items(critical_qs, 'critique') + map_items(low_qs, 'bas')
        }
        return Response(data)

class RiskViewSet(APIView):
    def get(self, request, format=None):
        # Optional: filter by product id if provided
        prodid = request.GET.get('prodid')
        qs = Produit.objects.filter(quantite__gt=0)
        if prodid:
            qs = qs.filter(id=prodid)
        data = ProduitSerializer(qs, many=True).data
        return Response(data)

class LoginViewSet(APIView):
    def get(self, request, format=None):
            username = request.GET.get('username', False)
            password = request.GET.get('password', False)
            user = authenticate(username=username, password=password)
            if user is not None and user.is_active:
                return Response({'status': 'success', 'username': user.username, 'id': user.id})
            return Response({'status': 'error', 'message': 'Invalid credentials'}, status=401)

# API pour les Ventes
class VenteViewSet(TenantFilterMixin, viewsets.ModelViewSet):
    permission_classes = [IsAuthenticated]
    queryset = Vente.objects.select_related(
        'client', 'currency', 'warehouse', 'company'
    ).prefetch_related(
        Prefetch('lignes', queryset=LigneVente.objects.select_related(
            'produit', 'currency', 'promotion').prefetch_related('produit__conditionnements')),
        Prefetch('paiements', queryset=PaiementVente.objects.select_related('created_by')),
    ).order_by('-date_vente')
    
    def perform_create(self, serializer):
        # Assigner la company de l'utilisateur connecté
        company = getattr(self.request, 'company', None)
        obj = serializer.save(company=company)
        try:
            log_event(self.request, 'vente.create', target=obj, metadata={'id': obj.id, 'numero': getattr(obj, 'numero', None)})
        except Exception:
            pass

    def create(self, request, *args, **kwargs):
        """Override create to return full VenteSerializer after creation"""
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        self.perform_create(serializer)
        instance = serializer.instance

        # Return full VenteSerializer representation
        output_serializer = VenteSerializer(instance)
        headers = self.get_success_headers(output_serializer.data)
        return Response(output_serializer.data, status=status.HTTP_201_CREATED, headers=headers)

    def perform_update(self, serializer):
        obj = serializer.save()
        try:
            log_event(self.request, 'vente.update', target=obj, metadata={'id': obj.id})
        except Exception:
            pass

    def perform_destroy(self, instance):
        mid = instance.id
        num = getattr(instance, 'numero', None)
        super().perform_destroy(instance)
        try:
            log_event(self.request, 'vente.delete', target=None, metadata={'id': mid, 'numero': num})
        except Exception:
            pass
    
    def get_serializer_class(self):
        if self.action in ['create', 'update', 'partial_update']:
            return VenteCreateSerializer
        return VenteSerializer

    def list(self, request, *args, **kwargs):
        """?limit=N : seulement les N dernières ventes (ex. « Dernières ventes » de la caisse).
        Avant, limit était ignoré : la caisse téléchargeait TOUTES les ventes (plusieurs Mo)."""
        limit = request.query_params.get('limit')
        if limit and str(limit).isdigit():
            qs = self.filter_queryset(self.get_queryset()).order_by('-date_vente', '-id')[:min(int(limit), 500)]
            return Response(self.get_serializer(qs, many=True).data)
        return super().list(request, *args, **kwargs)
    
    @action(detail=True, methods=['post'])
    def complete(self, request, pk=None):
        """Marquer une vente comme terminée"""
        from .models import ProductStock, StockMove
        from .serializers import BonLivraisonSerializer

        vente = self.get_object()
        if vente.statut != 'draft':
            return Response({'error': 'Vente déjà terminée ou annulée'}, status=400)

        with transaction.atomic():
            vente = Vente.objects.select_for_update().get(pk=vente.pk)
            if vente.statut != 'draft':
                return Response({'error': 'Vente déjà terminée ou annulée'}, status=400)

            lignes = list(vente.lignes.select_related('produit'))
            produit_ids = [l.produit_id for l in lignes]
            produits = {p.id: p for p in Produit.objects.select_for_update().filter(id__in=produit_ids).order_by('id')}

            # Contrôle et sortie sur le stock DU DÉPÔT de la vente (dépôt par défaut si aucun),
            # quantités cumulées par produit, sans plancher silencieux à 0.
            from django.core.exceptions import ValidationError as DjangoValidationError
            from .stock_utils import appliquer_mouvement, stock_depot, message_erreur
            depot = vente.warehouse or SystemConfig.ensure_default_warehouse(vente.company)
            if vente.warehouse_id is None:
                vente.warehouse = depot
            besoins = {}
            for ligne in lignes:   # quantité achetée + articles offerts en plus
                besoins[ligne.produit_id] = besoins.get(ligne.produit_id, 0) + ligne.quantite_sortie_stock()
            insuffisants = []
            for pid, demande in besoins.items():
                produit = produits[pid]
                dispo = stock_depot(produit, depot)
                if dispo < demande:
                    insuffisants.append({
                        'produit': produit.id,
                        'reference': produit.reference,
                        'designation': produit.designation,
                        'stock': dispo,
                        'demande': demande
                    })

            if insuffisants:
                txt = ', '.join(f"{x['designation']} ({x['stock']} disponible(s), {x['demande']} demandé(s))" for x in insuffisants)
                return Response({'detail': f"Stock insuffisant dans {depot.name} : {txt}", 'lignes': insuffisants}, status=400)

            # Promotions épuisées (« Usage max » / « Usage par client ») : la vente ne peut pas
            # être finalisée avec ce prix promotionnel
            epuisees = vente.promotions_epuisees(vente.lignes.select_related('promotion'))
            if epuisees:
                return Response({'detail': epuisees[0].message_usage_epuise(vente.client_id),
                                 'promotion': epuisees[0].pk}, status=400)

            vente.statut = 'completed'
            vente.save()
            # Hors crédit : le client paie à la validation (pas de champ « montant reçu » sur le PC)
            vente.enregistrer_paiement_validation(request.user if request.user.is_authenticated else None)
            # Compteur d'utilisation des promotions (idempotent : une fois par vente)
            vente.enregistrer_usage_promotions()

            try:
                for ligne in lignes:
                    qty = ligne.quantite_sortie_stock()
                    if qty > 0:
                        appliquer_mouvement(produits[ligne.produit_id], depot, -qty, 'VENTE', ref_id=str(vente.id),
                                            note=f"Vente {vente.numero} - finalisée", user=request.user)
            except DjangoValidationError as e:
                transaction.set_rollback(True)
                return Response({'detail': message_erreur(e)}, status=400)

            bl_error = None
            if not vente.bon_livraison_id:
                try:
                    lignes_data = [
                        {
                            'produit': l.produit_id,
                            'quantite': int(l.quantite or 0),
                            'prixU_snapshot': getattr(l, 'prixU_snapshot', getattr(produits[l.produit_id], 'prixU', 0))
                        }
                        for l in lignes
                    ]
                    bl_payload = {
                        'client': vente.client_id,
                        'statut': 'validated',
                        'lignes': lignes_data,
                    }
                    bl_ser = BonLivraisonSerializer(data=bl_payload)
                    bl_ser.is_valid(raise_exception=True)
                    bl = bl_ser.save(company=getattr(self.request, 'company', None))
                    vente.bon_livraison = bl
                    vente.save(update_fields=['bon_livraison'])
                except Exception as e:
                    logger.exception('Erreur creation BL lors de la finalisation de la vente: %s', e)
                    bl_error = str(e)

        try:
            log_event(self.request, 'vente.complete', target=vente, metadata={'id': vente.id, 'numero': getattr(vente, 'numero', None)})
        except Exception:
            pass

        response_data = {'status': 'Vente terminée', 'bl_id': vente.bon_livraison_id}
        if bl_error:
            response_data['bl_warning'] = f'Vente terminée mais le bon de livraison n\'a pas pu être créé: {bl_error}'
        return Response(response_data)
    
    @action(detail=True, methods=['post'])
    def create_bl(self, request, pk=None):
        """Créer manuellement le BL pour une vente terminée qui n'en a pas"""
        from .serializers import BonLivraisonSerializer
        vente = self.get_object()
        if vente.statut != 'completed':
            return Response({'detail': 'La vente doit être terminée pour créer un bon de livraison.'}, status=400)
        if vente.bon_livraison_id:
            return Response({'detail': 'Un bon de livraison existe déjà pour cette vente.', 'bl_id': vente.bon_livraison_id}, status=400)
        lignes = list(vente.lignes.select_related('produit'))
        if not lignes:
            return Response({'detail': 'La vente n\'a aucune ligne.'}, status=400)
        lignes_data = [
            {
                'produit': l.produit_id,
                'quantite': int(l.quantite or 0),
                'prixU_snapshot': l.prixU_snapshot,
            }
            for l in lignes
        ]
        bl_payload = {
            'client': vente.client_id,
            'statut': 'validated',
            'lignes': lignes_data,
        }
        bl_ser = BonLivraisonSerializer(data=bl_payload)
        bl_ser.is_valid(raise_exception=True)
        bl = bl_ser.save(company=getattr(request, 'company', None))
        vente.bon_livraison = bl
        vente.save(update_fields=['bon_livraison'])
        return Response({'detail': 'Bon de livraison créé avec succès.', 'bl_id': bl.id, 'bl_numero': bl.numero}, status=201)

    @action(detail=False, methods=['post'])
    def create_mobile_bl(self, request):
        """Créer un BL pour une vente mobile (VenteTourneeMobile)"""
        from .distribution_models import VenteTourneeMobile
        from .serializers import BonLivraisonSerializer

        mobile_id = request.data.get('mobile_id')
        if not mobile_id:
            return Response({'detail': 'mobile_id requis.'}, status=400)
        try:
            vm = VenteTourneeMobile.objects.select_related('client').get(pk=int(mobile_id))
        except (VenteTourneeMobile.DoesNotExist, ValueError):
            return Response({'detail': 'Vente mobile introuvable.'}, status=404)

        if vm.bon_livraison_id:
            return Response({'detail': 'Un bon de livraison existe déjà pour cette vente.', 'bl_id': vm.bon_livraison_id}, status=400)

        lignes = list(vm.lignes.select_related('produit').all())
        if not lignes:
            return Response({'detail': 'La vente mobile n\'a aucune ligne.'}, status=400)

        lignes_data = [
            {
                'produit': l.produit_id,
                'quantite': int(l.quantite or 0),
                'prixU_snapshot': float(l.prix_unitaire or 0),
            }
            for l in lignes
        ]
        bl_payload = {
            'client': vm.client_id,
            'statut': 'validated',
            'lignes': lignes_data,
        }
        bl_ser = BonLivraisonSerializer(data=bl_payload)
        bl_ser.is_valid(raise_exception=True)
        bl = bl_ser.save(company=getattr(request, 'company', None))
        vm.bon_livraison = bl
        vm.save(update_fields=['bon_livraison'])
        return Response({'detail': 'Bon de livraison créé avec succès.', 'bl_id': bl.id, 'bl_numero': bl.numero}, status=201)

    @action(detail=True, methods=['post'])
    def cancel(self, request, pk=None):
        """Annuler une vente et restaurer le stock"""
        vente = self.get_object()
        if vente.statut not in ['draft', 'completed']:
            return Response({'error': 'Vente déjà annulée'}, status=400)

        with transaction.atomic():
            vente = Vente.objects.select_for_update().get(pk=vente.pk)
            if vente.statut not in ['draft', 'completed']:
                return Response({'error': 'Vente déjà annulée'}, status=400)
            old_statut = vente.statut
            vente.statut = 'canceled'
            vente.save()

            # Un brouillon n'a jamais sorti de stock : rien à remettre (avant : le stock augmentait)
            lignes = list(vente.lignes.select_related('produit', 'promotion')) if old_statut == 'completed' else []
            produit_ids = [l.produit_id for l in lignes]
            produits = {p.id: p for p in Produit.objects.select_for_update().filter(id__in=produit_ids).order_by('id')}

            for ligne in lignes:
                produit = produits[ligne.produit_id]
                rendu = ligne.quantite_sortie_stock()   # achetés + offerts en plus
                produit.quantite += rendu
                produit.save(update_fields=['quantite'])

                if vente.warehouse:
                    ps, _ = ProductStock.objects.select_for_update().get_or_create(
                        produit=produit,
                        warehouse=vente.warehouse,
                        defaults={'quantity': 0}
                    )
                    ps.quantity += rendu
                    ps.save(update_fields=['quantity'])

                StockMove.objects.create(
                    produit=produit,
                    warehouse=vente.warehouse,
                    delta=rendu,
                    source='CORR',
                    ref_id=str(vente.id),
                    note=f"Annulation vente {vente.numero}"
                )

        try:
            log_event(self.request, 'vente.cancel', target=vente, metadata={'id': vente.id, 'numero': getattr(vente, 'numero', None), 'old_statut': old_statut})
        except Exception:
            pass
        return Response({'status': 'Vente annulée'})

    @action(detail=True, methods=['patch'], url_path='update-line-price')
    def update_line_price(self, request, pk=None):
        """Mettre à jour le prix unitaire d'une ligne de vente"""
        vente = self.get_object()
        ligne_id = request.data.get('ligne_id')
        new_price = request.data.get('prix_unitaire')

        if not ligne_id:
            return Response({'error': 'ligne_id requis'}, status=400)
        if new_price is None:
            return Response({'error': 'prix_unitaire requis'}, status=400)

        try:
            from decimal import Decimal
            from .models import LigneVente

            new_price = Decimal(str(new_price))
            if new_price < 0:
                return Response({'error': 'Le prix ne peut pas être négatif'}, status=400)

            ligne = LigneVente.objects.filter(id=ligne_id, vente=vente).first()
            if not ligne:
                return Response({'error': 'Ligne de vente non trouvée'}, status=404)

            # Mettre à jour le prix
            ligne.prixU_snapshot = new_price
            ligne.save(update_fields=['prixU_snapshot'])

            # Recalculer les totaux de la vente
            vente.recompute_totals()
            vente.save()

            try:
                log_event(self.request, 'vente.update_line_price', target=vente, metadata={
                    'vente_id': vente.id,
                    'ligne_id': ligne_id,
                    'new_price': float(new_price)
                })
            except Exception:
                pass

            # Retourner les données mises à jour
            return Response({
                'success': True,
                'ligne': {
                    'id': ligne.id,
                    'prixU_snapshot': float(ligne.prixU_snapshot),
                    'quantite': ligne.quantite,
                    'total': float(ligne.prixU_snapshot * ligne.quantite)
                },
                'vente': {
                    'total_ht': float(vente.total_ht),
                    'total_ttc': float(vente.total_ttc)
                }
            })
        except ValueError:
            return Response({'error': 'Format de prix invalide'}, status=400)
        except Exception as e:
            logger.exception('Erreur lors de la mise à jour du prix de la ligne: %s', e)
            return Response({'error': str(e)}, status=500)

    @action(detail=False)
    def stats(self, request):
        """Statistiques des ventes (filtrées par entreprise)"""
        from django.db.models import Sum, Count
        from django.utils import timezone
        from datetime import timedelta

        now = timezone.now()
        today = now.date()
        week_ago = today - timedelta(days=7)
        month_ago = today - timedelta(days=30)

        # Utiliser get_queryset() pour avoir le filtrage automatique par entreprise
        base_qs = self.get_queryset()

        stats = {
            'total_ventes': base_qs.filter(statut='completed').count(),
            'ventes_aujourd_hui': base_qs.filter(statut='completed', date_vente__date=today).count(),
            'ventes_semaine': base_qs.filter(statut='completed', date_vente__date__gte=week_ago).count(),
            'ventes_mois': base_qs.filter(statut='completed', date_vente__date__gte=month_ago).count(),
            'ca_total': base_qs.filter(statut='completed').aggregate(total=Sum('total_ttc'))['total'] or 0,
            'ca_aujourd_hui': base_qs.filter(statut='completed', date_vente__date=today).aggregate(total=Sum('total_ttc'))['total'] or 0,
            'ca_semaine': base_qs.filter(statut='completed', date_vente__date__gte=week_ago).aggregate(total=Sum('total_ttc'))['total'] or 0,
            'ca_mois': base_qs.filter(statut='completed', date_vente__date__gte=month_ago).aggregate(total=Sum('total_ttc'))['total'] or 0,
        }

        return Response(stats)

    @action(detail=False, methods=['get'])
    def all_sales(self, request):
        """Retourne toutes les ventes (web + mobiles) combinées.
        ?depuis=AAAA-MM-JJ : seulement les ventes depuis ce jour (liste de l'écran Ventes : 90 jours
        par défaut ; avant, tout l'historique à chaque ouverture de l'onglet)."""
        from API.distribution_models import VenteTourneeMobile
        from django.utils.dateparse import parse_date
        depuis = parse_date(str(request.query_params.get('depuis') or ''))

        # Ventes web
        web_sales = []
        ventes_web = self.get_queryset()
        if depuis:
            ventes_web = ventes_web.filter(date_vente__date__gte=depuis)
        for v in ventes_web:
            web_sales.append({
                'id': v.id,
                'source': 'web',
                'numero': v.numero,
                'date_vente': v.date_vente.isoformat() if v.date_vente else None,
                'client_id': v.client_id,
                'client_nom': v.client.nom if v.client else '',
                'client_prenom': v.client.prenom if v.client else '',
                'statut': v.statut,
                'total_ttc': float(v.total_ttc or 0),
                'montant_paye': float(v.get_montant_paye() if hasattr(v, 'get_montant_paye') else 0),
                'reste_a_payer': float(v.get_reste_a_payer() if hasattr(v, 'get_reste_a_payer') else v.total_ttc or 0),
                'type_paiement': v.type_paiement,
                'bon_livraison': v.bon_livraison_id,
            })

        # Ventes mobiles
        mobile_sales = []
        # Ventes mobiles limitées à l'entreprise de l'utilisateur (avant : toutes les entreprises).
        # Une vente appartient à l'entreprise par sa propre company, celle du client ou celle de
        # l'entrepôt du livreur ; les ventes sans aucune entreprise restent visibles, comme ailleurs.
        mobiles_qs = VenteTourneeMobile.objects.all()
        if not request.user.is_superuser:
            from django.db.models import Q as _Q
            from .securite_encaissements import company_connectee
            _company = company_connectee(request)
            # Entreprise de la vente : la sienne, sinon celle du client, sinon celle du livreur.
            sans_entreprise = _Q(company__isnull=True, client__company__isnull=True,
                                 tournee__livreur__entrepot__company__isnull=True)
            if _company is not None:
                mobiles_qs = mobiles_qs.filter(
                    _Q(company=_company)
                    | _Q(company__isnull=True, client__company=_company)
                    | _Q(company__isnull=True, client__company__isnull=True,
                         tournee__livreur__entrepot__company=_company)
                    | sans_entreprise
                )
            else:
                mobiles_qs = mobiles_qs.filter(sans_entreprise)
        try:
            if depuis:
                mobiles_qs = mobiles_qs.filter(date_vente__date__gte=depuis)
            for vm in mobiles_qs.select_related('client', 'tournee').order_by('-date_vente'):
                # Espèces : l'app enregistre l'argent reçu et, à part, la monnaie rendue.
                paye = float(vm.montant_paye or 0) - float(getattr(vm, 'montant_rendu', 0) or 0)
                reste = float(vm.montant_total or 0) - paye
                mobile_sales.append({
                    'id': f'mobile_{vm.id}',
                    'source': 'mobile',
                    'numero': vm.numero_vente,
                    'date_vente': vm.date_vente.isoformat() if vm.date_vente else None,
                    'client_id': vm.client_id,
                    'client_nom': vm.client.nom if vm.client else '',
                    'client_prenom': vm.client.prenom if vm.client else '',
                    'statut': 'completed' if vm.est_synchronise else 'synced',
                    'total_ttc': float(vm.montant_total or 0),
                    'montant_paye': paye,
                    'reste_a_payer': max(0, reste),
                    'type_paiement': vm.type_paiement,
                    'tournee': vm.tournee.numero_tournee if vm.tournee else None,
                    'bon_livraison': vm.bon_livraison_id,
                })
        except Exception as e:
            logger.warning(f"Erreur chargement ventes mobiles: {e}")

        # Combiner et trier par date
        all_sales = web_sales + mobile_sales
        all_sales.sort(key=lambda x: x['date_vente'] or '', reverse=True)

        return Response(all_sales)

    @action(detail=False, methods=['get'])
    def clients_avec_reste(self, request):
        """Liste des clients ayant un reste à payer sur leurs ventes (web + mobiles)"""
        from django.db.models import Sum, F, Value, DecimalField
        from django.db.models.functions import Coalesce
        from .distribution_models import VenteTourneeMobile

        clients_data = {}

        # 1. Récupérer les ventes WEB complétées avec reste à payer
        base_qs = self.get_queryset().filter(statut='completed')

        for vente in base_qs.select_related('client'):
            montant_paye = vente.get_montant_paye()
            reste = vente.get_reste_a_payer()

            if reste > 0:
                client_id = vente.client_id
                if client_id not in clients_data:
                    clients_data[client_id] = {
                        'client_id': client_id,
                        'client_nom': vente.client.nom if vente.client else '',
                        'client_prenom': vente.client.prenom if vente.client else '',
                        'telephone': getattr(vente.client, 'telephone', '') or '',
                        'total_ventes': 0,
                        'total_ttc': 0,
                        'total_paye': 0,
                        'reste_a_payer': 0,
                        'nombre_ventes': 0,
                    }

                clients_data[client_id]['total_ttc'] += float(vente.total_ttc or 0)
                clients_data[client_id]['total_paye'] += float(montant_paye)
                clients_data[client_id]['reste_a_payer'] += float(reste)
                clients_data[client_id]['nombre_ventes'] += 1

        # 2. Récupérer les ventes MOBILES avec reste à payer
        company = getattr(request.user, 'company', None) or getattr(request.user, 'selected_company', None)
        mobile_qs = VenteTourneeMobile.objects.select_related('client')
        if company:
            mobile_qs = mobile_qs.filter(company=company)

        for vente_mobile in mobile_qs:
            montant_total = float(vente_mobile.montant_total or 0)
            montant_paye = float(vente_mobile.montant_paye or 0)
            reste = montant_total - montant_paye

            if reste > 0:
                client_id = vente_mobile.client_id
                if client_id not in clients_data:
                    clients_data[client_id] = {
                        'client_id': client_id,
                        'client_nom': vente_mobile.client.nom if vente_mobile.client else '',
                        'client_prenom': vente_mobile.client.prenom if vente_mobile.client else '',
                        'telephone': getattr(vente_mobile.client, 'telephone', '') or '',
                        'total_ventes': 0,
                        'total_ttc': 0,
                        'total_paye': 0,
                        'reste_a_payer': 0,
                        'nombre_ventes': 0,
                    }

                clients_data[client_id]['total_ttc'] += montant_total
                clients_data[client_id]['total_paye'] += montant_paye
                clients_data[client_id]['reste_a_payer'] += reste
                clients_data[client_id]['nombre_ventes'] += 1

        # Convertir en liste et trier par reste à payer décroissant
        result = list(clients_data.values())
        result.sort(key=lambda x: x['reste_a_payer'], reverse=True)

        return Response(result)

    @action(detail=True, methods=['get'])
    def printable(self, request, pk=None):
        """Version imprimable de la vente — même format que la facture"""
        from django.http import HttpResponse
        import html as _html

        vente = self.get_object()
        cfg   = SystemConfig.get_solo(vente.company)
        company = vente.company
        client  = vente.client
        bl      = vente.bon_livraison

        def _e(v): return _html.escape(str(v or ''))

        co_name    = _e(cfg.ticket_company_name or (company.name if company else ''))
        co_adresse = _e(cfg.ticket_company_address or (company.adresse if company else ''))
        co_tel     = _e(cfg.ticket_company_phone or (company.telephone if company else ''))
        co_email   = _e(company.email if company else '')
        co_tax     = _e(company.tax_id if company else '')

        cl_nom     = _e(f'{client.nom} {client.prenom}'.strip())
        cl_adresse = _e(client.adresse or '')
        cl_tel     = _e(client.telephone or '')
        cl_email   = _e(client.email or '')
        cl_rc      = _e(client.rc or '')
        cl_nif     = _e(client.nif or '')
        cl_nis     = _e(client.nis or '')
        cl_ai      = _e(client.ai or '')

        fmt_date = lambda d: d.strftime('%d/%m/%Y') if d else '—'
        date_vente = fmt_date(vente.date_vente.date() if hasattr(vente.date_vente, 'date') else vente.date_vente)
        date_bl    = fmt_date(bl.date_creation) if bl else '—'
        bl_numero  = _e(bl.numero if bl else '—')

        def fmt(v):
            v = Decimal(str(v or 0))
            entier, dec = f'{v:.2f}'.split('.')
            entier_fmt = ''
            for i, c in enumerate(reversed(entier)):
                if i and i % 3 == 0:
                    entier_fmt = ' ' + entier_fmt
                entier_fmt = c + entier_fmt
            return f'{entier_fmt},{dec} DA'

        currency_sym = vente.currency.symbol if vente.currency else 'DA'

        rows_html = ''
        for l in vente.lignes.select_related('produit').prefetch_related('produit__conditionnements'):
            montant = l.prixU_snapshot * l.quantite
            upc = l.produit.get_unites_par_carton() if l.produit_id else 1
            rows_html += f"""
            <tr>
              <td>{_e(l.designation)}</td>
              <td class="r">{l.quantite:,} Unité(s)</td>
              <td class="c">{nb_cartons(l.quantite, upc)}</td>
              <td class="r">{l.prixU_snapshot:.4f}</td>
              <td class="r">—</td>
              <td class="r">—</td>
              <td class="r">{fmt(montant)}</td>
            </tr>"""

        remise_montant = Decimal(str(vente.total_ht or 0)) * Decimal(str(vente.remise_percent or 0)) / 100
        lettres = _nombre_en_lettres(vente.total_ttc)

        fiscal_client = ''
        if cl_rc or cl_nif:
            fiscal_client += f'<div class="fiscal">RC : {cl_rc}&nbsp;&nbsp;&nbsp;NIF : {cl_nif}</div>'
        if cl_nis or cl_ai:
            fiscal_client += f'<div class="fiscal">NIS : {cl_nis}&nbsp;&nbsp;&nbsp;ART : {cl_ai}</div>'
        if cl_tel or cl_email:
            fiscal_client += f'<div class="fiscal">Tél : {cl_tel}'
            if cl_email:
                fiscal_client += f'&nbsp;&nbsp;&nbsp;Email : {cl_email}'
            fiscal_client += '</div>'

        html_doc = f"""<!DOCTYPE html>
<html lang="fr">
<head>
  <meta charset="utf-8">
  <title>Vente {_e(vente.numero)}</title>
  <style>
    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    .c {{ text-align: center; }}
    body {{ font-family: Arial, Helvetica, sans-serif; font-size: 11px; color: #222; background: #fff; padding: 28px 32px; }}
    .header {{ display: flex; justify-content: space-between; align-items: flex-start; margin-bottom: 24px; }}
    .logo {{ font-size: 26px; font-style: italic; color: #b07830; font-weight: 300; letter-spacing: 1px; }}
    .company-info {{ text-align: right; font-size: 10.5px; color: #444; line-height: 1.6; }}
    .company-info strong {{ font-size: 12px; color: #222; }}
    .client-block {{ margin-bottom: 18px; font-size: 10.5px; line-height: 1.7; }}
    .client-block .client-name {{ font-weight: bold; font-size: 12px; text-transform: uppercase; }}
    .fiscal {{ color: #444; }}
    .facture-title {{ font-size: 22px; font-weight: bold; color: #b07830; margin: 20px 0 14px; }}
    .dates-row {{ width: 100%; border-collapse: collapse; margin-bottom: 16px; }}
    .dates-row th {{ background: #f0f0f0; border: 1px solid #ccc; padding: 5px 10px; font-size: 10px; color: #666; font-weight: normal; text-align: center; }}
    .dates-row td {{ border: 1px solid #ccc; padding: 5px 10px; text-align: center; font-size: 11px; }}
    .items-table {{ width: 100%; border-collapse: collapse; margin-bottom: 18px; }}
    .items-table thead tr {{ background: #f0f0f0; border-top: 2px solid #b07830; border-bottom: 1px solid #ccc; }}
    .items-table th {{ padding: 7px 8px; text-align: left; font-size: 10.5px; color: #444; font-weight: bold; border: 1px solid #ddd; }}
    .items-table td {{ padding: 6px 8px; border: 1px solid #e0e0e0; vertical-align: middle; }}
    .items-table tbody tr:nth-child(even) {{ background: #fafafa; }}
    .r {{ text-align: right; }}
    .totals-wrap {{ display: flex; justify-content: flex-end; margin-bottom: 14px; }}
    .totals-table {{ width: 340px; border-collapse: collapse; font-size: 11px; }}
    .totals-table td {{ padding: 5px 10px; border: 1px solid #ddd; }}
    .totals-table .label {{ color: #444; }}
    .totals-table .amount {{ text-align: right; font-weight: bold; }}
    .totals-table .row-total {{ background: #f5c4a0; }}
    .totals-table .row-ttc {{ background: #e8935a; color: #fff; font-weight: bold; }}
    .totals-table .mention {{ font-size: 9px; color: #666; font-style: italic; border: none; padding-top: 3px; text-align: right; }}
    .payment-block {{ margin-bottom: 14px; font-size: 10.5px; line-height: 1.8; color: #333; }}
    .lettres {{ font-style: italic; font-size: 10.5px; color: #333; border-top: 1px dashed #ccc; padding-top: 8px; margin-bottom: 32px; }}
    .signature {{ display: flex; justify-content: flex-end; margin-bottom: 40px; }}
    .signature-box {{ width: 200px; border-top: 1px solid #999; text-align: center; padding-top: 6px; font-size: 10px; color: #666; }}
    .footer {{ border-top: 1.5px solid #b07830; padding-top: 10px; display: flex; justify-content: space-between; font-size: 9.5px; color: #444; line-height: 1.6; }}
    .footer-col {{ width: 32%; }}
    .footer-col strong {{ color: #222; font-size: 10px; }}
    .print-btn {{ position: fixed; top: 16px; right: 16px; padding: 8px 18px; background: #b07830; color: #fff; border: none; border-radius: 4px; cursor: pointer; font-size: 13px; font-family: Arial, sans-serif; box-shadow: 0 2px 6px rgba(0,0,0,0.2); }}
    .print-btn:hover {{ background: #8a5e22; }}
    @media print {{ .print-btn {{ display: none; }} body {{ padding: 10px 14px; }} }}
  </style>
</head>
<body>
  <button class="print-btn" onclick="window.print()">🖨 Imprimer</button>

  <div class="header">
    <div class="logo">{co_name}</div>
    <div class="company-info">
      <strong>{co_name}</strong><br>
      {co_adresse.replace(chr(10), '<br>')}<br>
      {'Tél : ' + co_tel if co_tel else ''}
      {'&nbsp;&nbsp;|&nbsp;&nbsp;' + co_email if co_email else ''}
    </div>
  </div>

  <div class="client-block">
    <div class="client-name">{cl_nom}</div>
    <div>{cl_adresse}</div>
    {fiscal_client}
  </div>

  <div class="facture-title">Bon de Vente {_e(vente.numero)}</div>

  <table class="dates-row">
    <thead>
      <tr>
        <th>Date de vente</th>
        <th>Date BL</th>
        <th>N° Vente</th>
        <th>N° BL / Référence</th>
      </tr>
    </thead>
    <tbody>
      <tr>
        <td>{date_vente}</td>
        <td>{date_bl}</td>
        <td>{_e(vente.numero)}</td>
        <td>{bl_numero}</td>
      </tr>
    </tbody>
  </table>

  <table class="items-table">
    <thead>
      <tr>
        <th>Désignation</th>
        <th class="r">Quantité</th>
        <th class="c">Nb cartons</th>
        <th class="r">Prix unitaire</th>
        <th class="r">Remise</th>
        <th class="r">TVA</th>
        <th class="r">Montant</th>
      </tr>
    </thead>
    <tbody>{rows_html}</tbody>
  </table>

  <div class="totals-wrap">
    <table class="totals-table">
      <tr>
        <td class="label">Montant hors taxes</td>
        <td class="amount">{fmt(vente.total_ht)}</td>
      </tr>
      {'<tr><td class="label">Remise (' + str(vente.remise_percent) + '%)</td><td class="amount">- ' + fmt(remise_montant) + '</td></tr>' if vente.remise_percent else ''}
      <tr class="row-total">
        <td class="label">Total</td>
        <td class="amount">{fmt(vente.total_ttc)}</td>
      </tr>
      <tr class="row-ttc">
        <td>NET TTC</td>
        <td class="amount">{fmt(vente.total_ttc)}</td>
      </tr>
      <tr><td colspan="2" class="mention">Montant total en toutes lettres</td></tr>
      <tr><td colspan="2" class="mention">Les montants sont indiqués en Dinars Algériens (DA)</td></tr>
    </table>
  </div>

  <div class="payment-block">
    <strong>Confirmation de vente :</strong> {_e(vente.numero)}<br>
    <strong>Mode de paiement :</strong> {_e(vente.get_type_paiement_display())}
  </div>

  <div class="lettres">
    <strong>Totalité en lettres :</strong> {_html.escape(lettres)}
  </div>

  <div class="signature">
    <div class="signature-box">Signature &amp; Cachet</div>
  </div>

  <div class="footer">
    <div class="footer-col"><strong>{co_name}</strong><br>{co_adresse.replace(chr(10), '<br>')}</div>
    <div class="footer-col">{('NIF : ' + co_tax + '<br>') if co_tax else ''}</div>
    <div class="footer-col" style="text-align:right">
      {('Tél : ' + co_tel + '<br>') if co_tel else ''}
      {('Email : ' + co_email) if co_email else ''}
    </div>
  </div>

</body>
</html>"""
        return HttpResponse(html_doc, content_type='text/html; charset=utf-8')

    @action(detail=True, methods=['get'])
    def ticket(self, request, pk=None):
        """Générer un ticket de caisse pour la vente"""
        from django.http import HttpResponse
        from datetime import datetime

        vente = self.get_object()
        cfg = SystemConfig.get_solo(vente.company)
        co = vente.company

        # Informations de l'entreprise : paramètres « ticket », sinon la fiche de l'entreprise
        company_name = cfg.ticket_company_name or (co.name if co else '') or "Votre Entreprise"
        company_address = cfg.ticket_company_address or (getattr(co, 'adresse', '') if co else '') or ""
        company_phone = cfg.ticket_company_phone or (getattr(co, 'telephone', '') if co else '') or ""
        footer_message = cfg.ticket_footer_message or "Merci de votre visite !"

        # Devise
        currency_symbol = vente.currency.symbol if vente.currency else 'DA'

        # Générer les lignes du ticket
        lignes_html = ''
        for ligne in vente.lignes.all():
            total_ligne = ligne.quantite * ligne.prixU_snapshot
            lignes_html += f"""
            <tr>
                <td style="padding: 5px 0; border-bottom: 1px dashed #ddd;">{ligne.designation}</td>
                <td style="padding: 5px 0; border-bottom: 1px dashed #ddd; text-align: center;">{ligne.quantite}</td>
                <td style="padding: 5px 0; border-bottom: 1px dashed #ddd; text-align: right;">{ligne.prixU_snapshot:.2f}</td>
                <td style="padding: 5px 0; border-bottom: 1px dashed #ddd; text-align: right; font-weight: bold;">{total_ligne:.2f}</td>
            </tr>
            """

        # Calculs
        remise_montant = vente.total_ht * (vente.remise_percent / 100) if vente.remise_percent else 0

        html = f"""
        <!DOCTYPE html>
        <html>
        <head>
            <meta charset="utf-8">
            <title>Ticket - {vente.numero}</title>
            <style>
                body {{
                    font-family: 'Courier New', monospace;
                    max-width: 300px;
                    margin: 0 auto;
                    padding: 10px;
                    font-size: 12px;
                }}
                .header {{
                    text-align: center;
                    margin-bottom: 15px;
                    border-bottom: 2px solid #000;
                    padding-bottom: 10px;
                }}
                .company-name {{
                    font-size: 16px;
                    font-weight: bold;
                    margin-bottom: 5px;
                }}
                .company-info {{
                    font-size: 10px;
                    margin: 2px 0;
                }}
                .ticket-info {{
                    margin: 15px 0;
                    font-size: 11px;
                }}
                table {{
                    width: 100%;
                    border-collapse: collapse;
                    margin: 10px 0;
                }}
                th {{
                    text-align: left;
                    border-bottom: 2px solid #000;
                    padding: 5px 0;
                    font-size: 11px;
                }}
                .totals {{
                    border-top: 2px solid #000;
                    margin-top: 10px;
                    padding-top: 10px;
                }}
                .total-line {{
                    display: flex;
                    justify-content: space-between;
                    margin: 5px 0;
                }}
                .total-final {{
                    font-size: 14px;
                    font-weight: bold;
                    border-top: 2px solid #000;
                    padding-top: 5px;
                    margin-top: 5px;
                }}
                .footer {{
                    text-align: center;
                    margin-top: 15px;
                    border-top: 2px solid #000;
                    padding-top: 10px;
                    font-size: 10px;
                }}
                @media print {{
                    body {{ margin: 0; padding: 5px; }}
                }}
            </style>
        </head>
        <body>
            <div class="header">
                <div class="company-name">{company_name}</div>
                {f'<div class="company-info">{company_address}</div>' if company_address else ''}
                {f'<div class="company-info">Tél: {company_phone}</div>' if company_phone else ''}
            </div>

            <div class="ticket-info">
                <div><strong>Ticket N°:</strong> {vente.numero}</div>
                <div><strong>Date:</strong> {vente.date_vente.strftime('%d/%m/%Y %H:%M')}</div>
                <div><strong>Client:</strong> {vente.client.nom} {vente.client.prenom if vente.client.prenom else ''}</div>
                <div><strong>Paiement:</strong> {vente.get_type_paiement_display()}</div>
            </div>

            <table>
                <thead>
                    <tr>
                        <th>Article</th>
                        <th style="text-align: center;">Qté</th>
                        <th style="text-align: right;">P.U.</th>
                        <th style="text-align: right;">Total</th>
                    </tr>
                </thead>
                <tbody>
                    {lignes_html}
                </tbody>
            </table>

            <div class="totals">
                <div class="total-line">
                    <span>Sous-total HT:</span>
                    <span>{vente.total_ht:.2f} {currency_symbol}</span>
                </div>
                {f'<div class="total-line"><span>Remise ({vente.remise_percent}%):</span><span>-{remise_montant:.2f} {currency_symbol}</span></div>' if vente.remise_percent else ''}
                <div class="total-line total-final">
                    <span>TOTAL TTC:</span>
                    <span>{vente.total_ttc:.2f} {currency_symbol}</span>
                </div>
            </div>

            <div class="footer">
                {footer_message}
                <br><br>
                -- Ticket généré le {datetime.now().strftime('%d/%m/%Y à %H:%M')} --
            </div>
        </body>
        </html>
        """

        return HttpResponse(html, content_type='text/html; charset=utf-8')

class WarehouseViewSet(TenantFilterMixin, viewsets.ModelViewSet):
    queryset = Warehouse.objects.all().order_by('name')
    serializer_class = WarehouseSerializer

    permission_classes = [IsAuthenticated]

    def perform_create(self, serializer):
        # Assigner la company de l'utilisateur connecté
        if hasattr(self.request, 'company') and self.request.company is not None:
            obj = serializer.save(company=self.request.company)
        else:
            obj = serializer.save()
        try:
            log_event(self.request, 'warehouse.create', target=obj, metadata={'id': obj.id, 'code': getattr(obj, 'code', None)})
        except Exception:
            pass

    def perform_update(self, serializer):
        obj = serializer.save()
        try:
            log_event(self.request, 'warehouse.update', target=obj, metadata={'id': obj.id})
        except Exception:
            pass
    pagination_class = None

    def get_queryset(self):
        # Pour les requêtes de lecture sans authentification, retourner tous les entrepôts actifs
        if self.action in ['list', 'retrieve'] and not self.request.user.is_authenticated:
            qs = Warehouse.objects.all().order_by('name')
        else:
            qs = super().get_queryset()

        include_inactive = self.request.query_params.get('include_inactive')
        if include_inactive in (None, '', '0', 'false', 'False'):
            qs = qs.filter(is_active=True)
        return qs

    def perform_destroy(self, instance):
        # Prevent deletion if any product stock exists for this warehouse
        if ProductStock.objects.filter(warehouse=instance).exists():
            from rest_framework.exceptions import ValidationError
            raise ValidationError({'detail': "Impossible de supprimer: l'entrepôt est utilisé par des stocks. Mettez-le inactif à la place."})
        return super().perform_destroy(instance)

class ProductStockViewSet(WarehouseRelatedTenantMixin, viewsets.ModelViewSet):
    # Les produits supprimés (désactivés) n'apparaissent plus dans les stocks
    queryset = ProductStock.objects.select_related('produit','warehouse').prefetch_related('produit__conditionnements').filter(produit__is_active=True)
    serializer_class = ProductStockSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend]
    filterset_fields = ['produit', 'warehouse']
    pagination_class = None

    def _recompute_product_total(self, produit_id):
        # Verrouille la ligne produit le temps du recalcul pour éviter
        # qu'une écriture concurrente (édition manuelle, autre mouvement) ne soit perdue.
        produit = Produit.objects.select_for_update().get(pk=produit_id)
        total = produit.stocks.aggregate(total=Sum('quantity')).get('total') or 0
        produit.quantite = total
        produit.save(update_fields=['quantite'])

    @transaction.atomic
    def perform_create(self, serializer):
        obj = serializer.save()
        self._recompute_product_total(obj.produit_id)

    @transaction.atomic
    def perform_update(self, serializer):
        obj = serializer.save()
        self._recompute_product_total(obj.produit_id)

    @transaction.atomic
    def perform_destroy(self, instance):
        produit_id = instance.produit_id
        super().perform_destroy(instance)
        self._recompute_product_total(produit_id)

    MOTIFS_CORRECTION = {
        'INV': 'Inventaire (comptage)',
        'CASSE': 'Casse',
        'PERTE': 'Perte / vol',
        'CORR': 'Erreur de saisie',
        'AUTRE': 'Autre',
    }

    @action(detail=False, methods=['post'], url_path='corriger')
    def corriger(self, request):
        """Corriger la quantité d'un produit dans un entrepôt, AVEC un motif et une trace
        (mouvement de stock + journal d'audit). Avant, la quantité était remplacée sans trace.

        POST /API/stocks/corriger/
        { "produit": 12, "warehouse": 5, "nouvelle_quantite": 172, "motif": "CASSE", "note": "..." }
        """
        d = request.data
        motif = str(d.get('motif') or '').upper()
        if motif not in self.MOTIFS_CORRECTION:
            return Response({'detail': 'Choisissez le motif de la correction.'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            nouvelle = int(str(d.get('nouvelle_quantite')).strip())
        except (TypeError, ValueError):
            return Response({'detail': 'La nouvelle quantité doit être un nombre entier.'}, status=status.HTTP_400_BAD_REQUEST)
        if nouvelle < 0:
            return Response({'detail': 'La quantité ne peut pas être négative.'}, status=status.HTTP_400_BAD_REQUEST)
        produit = Produit.objects.filter(pk=d.get('produit'), is_active=True).first()
        warehouse = Warehouse.objects.filter(pk=d.get('warehouse')).first()
        if not produit or not warehouse:
            return Response({'detail': 'Produit ou entrepôt introuvable.'}, status=status.HTTP_404_NOT_FOUND)
        note = str(d.get('note') or '').strip()[:200]
        with transaction.atomic():
            ps, _ = ProductStock.objects.select_for_update().get_or_create(
                produit=produit, warehouse=warehouse, defaults={'quantity': 0})
            avant = ps.quantity or 0
            delta = nouvelle - avant
            if delta == 0:
                return Response({'detail': 'La quantité est déjà celle-ci : rien à corriger.', 'avant': avant,
                                 'apres': nouvelle, 'delta': 0})
            ps.quantity = nouvelle
            ps.save(update_fields=['quantity'])
            StockMove.objects.create(
                produit=produit, warehouse=warehouse, delta=delta,
                source=motif if motif != 'AUTRE' else 'AUTRE', ref_id=f'CORR-{ps.pk}',
                note=(f"Correction ({self.MOTIFS_CORRECTION[motif]}) par {request.user.username} : {avant} → {nouvelle}"
                      + (f" — {note}" if note else ''))[:200])
            self._recompute_product_total(produit.pk)
        try:
            from API.audit import log_event
            log_event(request, 'stock.correction', target=ps,
                      metadata={'produit': produit.pk, 'warehouse': warehouse.pk, 'avant': avant,
                                'apres': nouvelle, 'motif': motif, 'note': note})
        except Exception:
            pass
        return Response({'avant': avant, 'apres': nouvelle, 'delta': delta,
                         'motif': self.MOTIFS_CORRECTION[motif], 'produit': produit.designation,
                         'entrepot': f'{warehouse.code} - {warehouse.name}'}, status=status.HTTP_201_CREATED)

class LigneVenteViewSet(viewsets.ModelViewSet):
    queryset = LigneVente.objects.all()
    serializer_class = LigneVenteSerializer

class PaiementVenteViewSet(viewsets.ModelViewSet):
    """
    ViewSet pour gérer les paiements des ventes.
    Permet de créer, lister, modifier et supprimer des paiements.
    """
    queryset = PaiementVente.objects.all()
    serializer_class = PaiementVenteSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        """Filtrer les paiements par vente si le paramètre est fourni"""
        queryset = super().get_queryset()
        vente_id = self.request.query_params.get('vente', None)
        if vente_id:
            queryset = queryset.filter(vente_id=vente_id)
        return queryset.select_related('vente', 'created_by')

    def create(self, request, *args, **kwargs):
        """Créer un paiement avec gestion d'erreur améliorée"""
        try:
            # Log des données reçues pour debug
            logger.info(f"Données de paiement reçues: {request.data}")

            # Vérifier les champs requis
            if not request.data.get('vente'):
                return Response(
                    {'error': 'Le champ "vente" est requis'},
                    status=status.HTTP_400_BAD_REQUEST
                )

            if not request.data.get('montant'):
                return Response(
                    {'error': 'Le champ "montant" est requis'},
                    status=status.HTTP_400_BAD_REQUEST
                )

            # Valider que le montant est positif
            try:
                montant = float(request.data.get('montant', 0))
                if montant <= 0:
                    return Response(
                        {'error': 'Le montant doit être supérieur à 0'},
                        status=status.HTTP_400_BAD_REQUEST
                    )
            except (ValueError, TypeError):
                return Response(
                    {'error': 'Le montant doit être un nombre valide'},
                    status=status.HTTP_400_BAD_REQUEST
                )

            # Vérifier que la vente existe (« mobile_12 » = vente d'un livreur : réglée par
            # /API/distribution/ventes/encaisser/ ; avant : erreur serveur 500 ici)
            if not str(request.data.get('vente')).strip().isdigit():
                return Response(
                    {'error': "Vente du livreur : enregistrez le règlement depuis la vente du livreur "
                              "(/API/distribution/ventes/encaisser/)."},
                    status=status.HTTP_400_BAD_REQUEST
                )
            try:
                vente = Vente.objects.get(id=request.data.get('vente'))
            except Vente.DoesNotExist:
                return Response(
                    {'error': f'Vente {request.data.get("vente")} introuvable'},
                    status=status.HTTP_400_BAD_REQUEST
                )

            # Continuer avec la création normale
            return super().create(request, *args, **kwargs)

        except Exception as e:
            logger.error(f"Erreur lors de la création du paiement: {str(e)}")
            return Response(
                {'error': f'Erreur lors de la création du paiement: {str(e)}'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

    def perform_create(self, serializer):
        """Associer l'utilisateur actuel au paiement"""
        serializer.save(created_by=self.request.user)

# API pour les Devises et Taux de Change
class SystemConfigView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    @staticmethod
    def _company_utilisateur(request):
        """Entreprise de l'utilisateur. Avec le JWT de l'appli mobile, le middleware ne remplit pas
        request.company : on passe par le profil, puis par le van du livreur."""
        return getattr(request, 'company', None) or SystemConfig.company_of_user(request.user)

    @staticmethod
    def _entreprise(cfg, company):
        return {
            'nom': cfg.ticket_company_name or (company.name if company else ''),
            'adresse': cfg.ticket_company_address or (company.adresse if company else ''),
            'telephone': cfg.ticket_company_phone or (company.telephone if company else ''),
            'email': company.email if company else '',
            'nif': company.tax_id if company else '',
        }

    def get(self, request):
        """Get system configuration"""
        try:
            company = self._company_utilisateur(request)
            cfg = SystemConfig.get_solo(company)
            if not cfg.default_warehouse:
                try:
                    cfg.default_warehouse = SystemConfig.ensure_default_warehouse(company)
                except Exception as e:
                    logger.warning(f"Could not ensure default warehouse: {e}")

            # Inclure les détails de la devise par défaut
            currency_data = None
            if cfg.default_currency:
                currency_data = {
                    'id': cfg.default_currency.id,
                    'code': cfg.default_currency.code,
                    'name': cfg.default_currency.name,
                    'symbol': cfg.default_currency.symbol
                }

            return Response({
                'default_warehouse': getattr(cfg.default_warehouse, 'id', None),
                'depot_commandes_mobile': getattr(cfg.depot_commandes_mobile, 'id', None),
                'default_currency': getattr(cfg.default_currency, 'id', None),
                'default_currency_details': currency_data,
                'language': cfg.language or 'fr',
                'auto_print_ticket': cfg.auto_print_ticket,
                'ticket_footer_message': cfg.ticket_footer_message or '',
                'ticket_company_name': cfg.ticket_company_name or '',
                'ticket_company_address': cfg.ticket_company_address or '',
                'ticket_company_phone': cfg.ticket_company_phone or '',
                # Coordonnées imprimées sur les documents (mêmes règles que les BL/factures web) :
                # paramètres « ticket » d'abord, sinon la fiche de l'entreprise de l'utilisateur.
                'entreprise': self._entreprise(cfg, company),
            })
        except Exception as e:
            logger.exception("Error in SystemConfigView.get")
            return Response({'error': str(e)}, status=500)

    def put(self, request):
        """Update system configuration (administrateurs seulement)"""
        # Lecture (GET) : tout utilisateur connecté (le téléphone lit les coordonnées de la
        # société). Modification : administrateur du bureau seulement. Avant : n'importe quel
        # compte connecté, y compris un livreur, pouvait changer les paramètres de l'entreprise.
        from .securite_encaissements import livreur_connecte
        user = request.user
        if not (user.is_superuser or (user.is_staff and livreur_connecte(user) is None)):
            return Response({'error': "Seul un administrateur peut modifier les paramètres."},
                            status=status.HTTP_403_FORBIDDEN)
        try:
            company = self._company_utilisateur(request)
            cfg = SystemConfig.get_solo(company)
            # Seuls les entrepôts de l'entreprise (ou sans entreprise) peuvent être choisis
            entrepots_visibles = SystemConfig.warehouses_of(company)
            wid = request.data.get('default_warehouse')

            # Absent de la requête (ex. bouton « Enregistrer » de l'onglet Caisse) : on n'y touche pas.
            # Avant, tout enregistrement partiel effaçait l'entrepôt par défaut.
            if 'default_warehouse' not in request.data:
                pass
            elif wid:
                try:
                    w = entrepots_visibles.get(pk=int(wid))
                    if not w.is_active:
                        return Response({
                            'error': 'Cet entrepôt est inactif. Veuillez en sélectionner un autre.'
                        }, status=400)
                    cfg.default_warehouse = w
                except Warehouse.DoesNotExist:
                    return Response({
                        'error': f'Entrepôt #{wid} introuvable'
                    }, status=404)
                except ValueError:
                    return Response({
                        'error': 'ID d\'entrepôt invalide'
                    }, status=400)
            else:
                cfg.default_warehouse = None

            # Dépôt source par défaut des commandes clients mobiles (seulement si envoyé ; vide = aucun)
            if 'depot_commandes_mobile' in request.data:
                did = request.data.get('depot_commandes_mobile')
                if did:
                    try:
                        dw = entrepots_visibles.get(pk=int(did))
                    except (Warehouse.DoesNotExist, ValueError, TypeError):
                        return Response({'error': f'Dépôt #{did} introuvable'}, status=404)
                    if not dw.is_active:
                        return Response({'error': f"Le dépôt {dw.name} est inactif"}, status=400)
                    if 'van' in (dw.code or '').lower():
                        return Response({'error': f"{dw.name} est un van : choisissez un dépôt"}, status=400)
                    cfg.depot_commandes_mobile = dw
                else:
                    cfg.depot_commandes_mobile = None

            # Mettre à jour la devise par défaut si fournie
            cid = request.data.get('default_currency')
            if cid:
                try:
                    from .models import Currency
                    curr = Currency.objects.get(pk=int(cid))
                    cfg.default_currency = curr
                except Currency.DoesNotExist:
                    return Response({
                        'error': f'Devise #{cid} introuvable'
                    }, status=404)
                except ValueError:
                    return Response({
                        'error': 'ID de devise invalide'
                    }, status=400)
            elif 'default_currency' in request.data and not cid:
                cfg.default_currency = None

            # Mettre à jour la langue si fournie
            if 'language' in request.data:
                lang = request.data.get('language', 'fr')
                if lang in ['fr', 'en', 'ar']:
                    cfg.language = lang
                else:
                    return Response({'error': 'Langue non supportée'}, status=400)

            # Mettre à jour les paramètres de caisse si fournis
            if 'auto_print_ticket' in request.data:
                cfg.auto_print_ticket = bool(request.data.get('auto_print_ticket'))
            if 'ticket_footer_message' in request.data:
                cfg.ticket_footer_message = request.data.get('ticket_footer_message', '')
            if 'ticket_company_name' in request.data:
                cfg.ticket_company_name = request.data.get('ticket_company_name', '')
            if 'ticket_company_address' in request.data:
                cfg.ticket_company_address = request.data.get('ticket_company_address', '')
            if 'ticket_company_phone' in request.data:
                cfg.ticket_company_phone = request.data.get('ticket_company_phone', '')

            cfg.save()

            return Response({
                'default_warehouse': getattr(cfg.default_warehouse, 'id', None),
                'depot_commandes_mobile': getattr(cfg.depot_commandes_mobile, 'id', None),
                'message': 'Configuration mise à jour avec succès'
            })
        except Exception as e:
            logger.exception("Error in SystemConfigView.put")
            return Response({'error': str(e)}, status=500)

class IsAdminOrReadOnlyAuthenticated(permissions.BasePermission):
    """Paramètres de l'entreprise (devises, taux, secteurs, types de prix) : lecture pour tout
    utilisateur connecté (l'application mobile lit secteurs et types de prix), modification
    réservée aux administrateurs du bureau — même règle que SystemConfigView.put : superutilisateur,
    ou is_staff qui n'est pas un livreur. Avant : secteurs / types de prix modifiables par
    n'importe quel compte connecté, devises / taux par un livreur is_staff."""
    message = ("Seul un administrateur peut modifier ce paramètre. Pour corriger : demandez "
               "à un administrateur de faire la modification.")

    message_partage = ("Seul un super-administrateur peut modifier un paramètre partagé par toutes "
                       "les entreprises. Pour corriger : créez votre propre élément dans votre "
                       "entreprise, ou désactivez-le seulement si c'est le vôtre.")

    def has_permission(self, request, view):
        user = request.user
        if not (user and user.is_authenticated):
            return False
        if request.method in permissions.SAFE_METHODS:
            return True
        from .securite_encaissements import livreur_connecte
        if not (user.is_superuser or (user.is_staff and livreur_connecte(user) is None)):
            return False
        # Modèles sans entreprise (devises, taux) : partagés par toutes -> super-administrateur
        if not getattr(view, 'ecriture_par_entreprise', False) and not user.is_superuser:
            self.message = self.message_partage
            return False
        return True

    def has_object_permission(self, request, view, obj):
        if request.method in permissions.SAFE_METHODS or request.user.is_superuser:
            return True
        company_id = getattr(obj, 'company_id', None)
        if company_id is None:
            # Objet partagé (company vide, ex. type DETAIL) : super-administrateur seulement
            self.message = self.message_partage
            return False
        from .tenant import entreprise_de
        company = entreprise_de(request)
        return company is not None and company.pk == company_id

class CurrencyViewSet(viewsets.ModelViewSet):
    queryset = Currency.objects.all()
    serializer_class = CurrencySerializer
    permission_classes = [IsAdminOrReadOnlyAuthenticated]

    def perform_create(self, serializer):
        obj = serializer.save()
        try:
            log_event(self.request, 'currency.create', target=obj, metadata={'id': obj.id, 'code': obj.code})
        except Exception:
            pass

    def perform_update(self, serializer):
        obj = serializer.save()
        try:
            log_event(self.request, 'currency.update', target=obj, metadata={'id': obj.id, 'code': obj.code})
        except Exception:
            pass

    def perform_destroy(self, instance):
        cid = instance.id
        code = instance.code
        super().perform_destroy(instance)
        try:
            log_event(self.request, 'currency.delete', target=None, metadata={'id': cid, 'code': code})
        except Exception:
            pass
    
    @action(detail=False)
    def default(self, request):
        """Obtenir la devise par défaut"""
        default_currency = SystemConfig.for_request(request).default_currency or Currency.get_default()
        if default_currency:
            serializer = self.get_serializer(default_currency)
            return Response(serializer.data)
        return Response({'error': 'Aucune devise par défaut définie'}, status=404)
    
    @action(detail=True, methods=['post'])
    def set_default(self, request, pk=None):
        """Définir une devise comme devise par défaut"""
        currency = self.get_object()
        Currency.objects.filter(is_default=True).update(is_default=False)
        currency.is_default = True
        currency.save()
        try:
            log_event(self.request, 'currency.set_default', target=currency, metadata={'id': currency.id, 'code': currency.code})
        except Exception:
            pass
        return Response({'status': f'{currency.code} définie comme devise par défaut'})

class ExchangeRateViewSet(viewsets.ModelViewSet):
    queryset = ExchangeRate.objects.all()
    serializer_class = ExchangeRateSerializer
    permission_classes = [IsAdminOrReadOnlyAuthenticated]

    def perform_update(self, serializer):
        obj = serializer.save()
        try:
            log_event(self.request, 'exchange_rate.update', target=obj, metadata={'id': obj.id})
        except Exception:
            pass

    def perform_destroy(self, instance):
        rid = instance.id
        super().perform_destroy(instance)
        try:
            log_event(self.request, 'exchange_rate.delete', target=None, metadata={'id': rid})
        except Exception:
            pass
    
    def create(self, request, *args, **kwargs):
        """Créer ou mettre à jour un taux de change"""
        from_currency_id = request.data.get('from_currency')
        to_currency_id = request.data.get('to_currency')
        rate = request.data.get('rate')
        # Date du jour (date, pas datetime : un datetime faisait échouer la réponse en 500
        # « Expected a `date`, but got a `datetime` » alors que le taux était enregistré)
        date = request.data.get('date') or timezone.localdate()
        try:
            log_event(request, 'exchange_rate.upsert', target=None, metadata={'from': from_currency_id, 'to': to_currency_id, 'rate': rate, 'date': str(date)})
        except Exception:
            pass
        
        # Vérifier si un taux existe déjà pour cette date
        existing_rate = ExchangeRate.objects.filter(
            from_currency_id=from_currency_id,
            to_currency_id=to_currency_id,
            date=date
        ).first()
        
        if existing_rate:
            # Mettre à jour le taux existant
            existing_rate.rate = rate
            existing_rate.is_active = request.data.get('is_active', True)
            existing_rate.save()
            serializer = self.get_serializer(existing_rate)
            return Response(serializer.data, status=status.HTTP_200_OK)
        else:
            # Créer un nouveau taux
            return super().create(request, *args, **kwargs)
    
    @action(detail=False)
    def convert(self, request):
        """Convertir un montant entre deux devises"""
        amount = request.GET.get('amount')
        from_currency_id = request.GET.get('from_currency')
        to_currency_id = request.GET.get('to_currency')
        date = request.GET.get('date')  # Format YYYY-MM-DD
        
        if not all([amount, from_currency_id, to_currency_id]):
            return Response({'error': 'Paramètres manquants: amount, from_currency, to_currency'}, status=400)
        
        try:
            amount = Decimal(amount)
            from_currency = Currency.objects.get(id=from_currency_id)
            to_currency = Currency.objects.get(id=to_currency_id)
            
            if date:
                from datetime import datetime
                date = datetime.strptime(date, '%Y-%m-%d').date()
            
            converted_amount = ExchangeRate.convert_amount(amount, from_currency, to_currency, date)
            
            if converted_amount is not None:
                rate = ExchangeRate.get_rate(from_currency, to_currency, date)
                return Response({
                    'original_amount': amount,
                    'converted_amount': converted_amount,
                    'from_currency': from_currency.code,
                    'to_currency': to_currency.code,
                    'exchange_rate': rate,
                    'date': date or timezone.now().date()
                })
            else:
                return Response({'error': 'Taux de change non trouvé'}, status=404)
                
        except Currency.DoesNotExist:
            return Response({'error': 'Devise non trouvée'}, status=404)
        except ValueError as e:
            return Response({'error': f'Erreur de format: {str(e)}'}, status=400)
    
    @action(detail=False)
    def rates_matrix(self, request):
        """Obtenir une matrice des taux de change pour toutes les devises actives"""
        currencies = Currency.objects.filter(is_active=True)
        matrix = {}
        
        for from_curr in currencies:
            matrix[from_curr.code] = {}
            for to_curr in currencies:
                rate = ExchangeRate.get_rate(from_curr, to_curr)
                matrix[from_curr.code][to_curr.code] = {
                    'rate': rate,
                    'symbol_from': from_curr.symbol,
                    'symbol_to': to_curr.symbol
                }
        
        return Response({
            'currencies': [{'code': c.code, 'name': c.name, 'symbol': c.symbol} for c in currencies],
            'matrix': matrix
        })


# ==============================================
# VUES POUR EXPORTS DE RAPPORTS (Excel & PDF)
# ==============================================

from django.http import HttpResponse
from datetime import datetime
from .reports import (
    generate_stock_valuation_excel,
    generate_stock_valuation_pdf,
    generate_sales_report_excel,
    generate_sales_report_pdf,
    generate_inventory_report_excel,
    generate_inventory_report_pdf,
    generate_profit_report_excel,
    generate_profit_report_pdf,
    _get_profit_data,
    nom_societe_rapport,
    parametres_etat_stock,
    perimetre_rapport,
)
from rest_framework.decorators import renderer_classes
from rest_framework.renderers import JSONRenderer


class _RenduExportExcel(JSONRenderer):
    """`?format=excel|pdf` est aussi le paramètre de format de DRF : sans renderer de ce nom,
    DRF répondait 404 avant même d'entrer dans la vue. Les erreurs restent rendues en JSON."""
    format = 'excel'


class _RenduExportPdf(JSONRenderer):
    format = 'pdf'


_RENDUS_EXPORT = [JSONRenderer, _RenduExportExcel, _RenduExportPdf]


@api_view(['GET'])
@permission_classes([IsAuthenticated])
@renderer_classes(_RENDUS_EXPORT)
def export_stock_valuation(request):
    """
    Export du rapport de valorisation du stock
    Query params:
        - format: excel ou pdf (défaut: excel)
        - warehouse: ID de l'entrepôt (optionnel)
        - par_depot: 1 = détail et sous-totaux par dépôt
        - prix: vente (défaut) ou achat (administrateur + PIN du tableau des bénéfices)
    """
    from .benefices_acces import AccesRefuse
    export_format = request.GET.get('format', 'excel').lower()
    try:
        warehouse_id, par_depot, prix = parametres_etat_stock(request)
    except AccesRefuse as e:
        return Response({'error': e.message}, status=e.code)
    except Warehouse.DoesNotExist:
        return Response({'error': 'Entrepôt introuvable.'}, status=404)
    options = {'par_depot': par_depot, 'prix': prix, 'societe': nom_societe_rapport(request)}

    try:
        if export_format == 'pdf':
            buffer = generate_stock_valuation_pdf(warehouse_id, perimetre_rapport(request), **options)
            response = HttpResponse(buffer, content_type='application/pdf')
            filename = f'valorisation_stock_{datetime.now().strftime("%Y%m%d_%H%M%S")}.pdf'
            response['Content-Disposition'] = f'attachment; filename="{filename}"'
        else:
            buffer = generate_stock_valuation_excel(warehouse_id, perimetre_rapport(request), **options)
            response = HttpResponse(
                buffer,
                content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
            )
            filename = f'valorisation_stock_{datetime.now().strftime("%Y%m%d_%H%M%S")}.xlsx'
            response['Content-Disposition'] = f'attachment; filename="{filename}"'

        log_event(
            request=request,
            action='report.export_stock_valuation',
            target=None,
            metadata={'format': export_format, 'warehouse_id': warehouse_id}
        )

        return response

    except Warehouse.DoesNotExist:
        return Response({'error': 'Entrepôt introuvable.'}, status=404)
    except Exception as e:
        logger.exception(f"Erreur lors de l'export du rapport de valorisation: {e}")
        return Response({'error': str(e)}, status=500)


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def export_sales_report(request):
    """
    Export du rapport des ventes
    Query params:
        - format: excel ou pdf (défaut: excel)
        - start_date: date de début (format YYYY-MM-DD)
        - end_date: date de fin (format YYYY-MM-DD)
    """
    export_format = request.GET.get('format', 'excel').lower()
    start_date_str = request.GET.get('start_date', None)
    end_date_str = request.GET.get('end_date', None)

    start_date = None
    end_date = None

    try:
        if start_date_str:
            start_date = datetime.strptime(start_date_str, '%Y-%m-%d').date()
        if end_date_str:
            end_date = datetime.strptime(end_date_str, '%Y-%m-%d').date()

        if export_format == 'pdf':
            buffer = generate_sales_report_pdf(start_date, end_date, perimetre_rapport(request))
            response = HttpResponse(buffer, content_type='application/pdf')
            filename = f'rapport_ventes_{datetime.now().strftime("%Y%m%d_%H%M%S")}.pdf'
            response['Content-Disposition'] = f'attachment; filename="{filename}"'
        else:
            buffer = generate_sales_report_excel(start_date, end_date, perimetre_rapport(request))
            response = HttpResponse(
                buffer,
                content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
            )
            filename = f'rapport_ventes_{datetime.now().strftime("%Y%m%d_%H%M%S")}.xlsx'
            response['Content-Disposition'] = f'attachment; filename="{filename}"'

        log_event(
            request=request,
            action='report.export_sales',
            target=None,
            metadata={
                'format': export_format,
                'start_date': start_date_str,
                'end_date': end_date_str
            }
        )

        return response

    except ValueError as e:
        return Response({'error': f'Format de date invalide: {str(e)}'}, status=400)
    except Exception as e:
        logger.exception(f"Erreur lors de l'export du rapport de ventes: {e}")
        return Response({'error': str(e)}, status=500)


@api_view(['GET'])
@permission_classes([IsAuthenticated])
@renderer_classes(_RENDUS_EXPORT)
def export_inventory_report(request):
    """
    Export du rapport d'inventaire complet
    Query params:
        - format: excel ou pdf (défaut: excel)
        - warehouse: ID de l'entrepôt (optionnel, sinon tous les dépôts actifs)
    """
    export_format = request.GET.get('format', 'excel').lower()
    warehouse_id = (request.GET.get('warehouse') or '').strip() or None
    if warehouse_id is not None and not warehouse_id.isdigit():
        return Response({'error': 'Entrepôt introuvable.'}, status=404)
    options = {'warehouse_id': warehouse_id, 'societe': nom_societe_rapport(request)}

    try:
        if export_format == 'pdf':
            buffer = generate_inventory_report_pdf(perimetre_rapport(request), **options)
            response = HttpResponse(buffer, content_type='application/pdf')
            filename = f'inventaire_complet_{datetime.now().strftime("%Y%m%d_%H%M%S")}.pdf'
            response['Content-Disposition'] = f'attachment; filename="{filename}"'
        else:
            buffer = generate_inventory_report_excel(perimetre_rapport(request), **options)
            response = HttpResponse(
                buffer,
                content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
            )
            filename = f'inventaire_complet_{datetime.now().strftime("%Y%m%d_%H%M%S")}.xlsx'
            response['Content-Disposition'] = f'attachment; filename="{filename}"'

        log_event(
            request=request,
            action='report.export_inventory',
            target=None,
            metadata={'format': export_format}
        )

        return response

    except Warehouse.DoesNotExist:
        return Response({'error': 'Entrepôt introuvable.'}, status=404)
    except Exception as e:
        logger.exception(f"Erreur lors de l'export du rapport d'inventaire: {e}")
        return Response({'error': str(e)}, status=500)


def _refus_benefices(e):
    return Response({'detail': e.message, 'raison': e.raison}, status=e.code)


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def profit_data(request):
    """Données JSON pour le rapport des bénéfices (prix vente - prix achat moyen).
    Réservé à l'administrateur de l'entreprise, après saisie du code PIN."""
    from .benefices_acces import AccesRefuse, verifier_acces
    try:
        company = verifier_acces(request)
    except AccesRefuse as e:
        return _refus_benefices(e)
    from .reports import quantites_vendues
    def _date(nom):
        v = request.query_params.get(nom)
        try:
            return datetime.strptime(v, '%Y-%m-%d').date() if v else None
        except ValueError:
            return None
    debut, fin = _date('start_date'), _date('end_date')
    rows, total_benefice = _get_profit_data(company, debut, fin)
    _, ca_par_origine = quantites_vendues(company, debut, fin)
    results = []
    for r in rows:
        results.append({
            'reference': r['reference'],
            'designation': r['designation'],
            'prix_vente': float(r['prix_vente']),
            'prix_achat_moy': float(r['avg_achat']),
            'benefice_unit': float(r['benefice_unit']),
            'quantite_stock': r['qty'],
            'benefice_total': float(r['benefice_total']),
            # Réalisé : ventes PC + ventes du téléphone + commandes livrées
            'quantite_vendue': float(r['qte_vendue']),
            'ca_vendu': float(r['ca_vendu']),
            'benefice_realise': float(r['benefice_realise']),
        })
    return Response({
        'products': results,
        'total_benefice': float(total_benefice),
        'count': len(results),
        'ca_vendu': float(sum(ca_par_origine.values())),
        'ca_par_origine': {k: float(v) for k, v in ca_par_origine.items()},
        'total_benefice_realise': float(sum((r['benefice_realise'] for r in rows), Decimal('0'))),
        'periode': {'debut': debut.isoformat() if debut else None, 'fin': fin.isoformat() if fin else None},
    })


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def export_profit_report(request):
    """Export du rapport des bénéfices (Excel ou PDF). Mêmes droits que profit_data."""
    from .benefices_acces import AccesRefuse, verifier_acces
    try:
        company = verifier_acces(request)
    except AccesRefuse as e:
        return _refus_benefices(e)
    export_format = request.GET.get('format', 'excel').lower()
    try:
        if export_format == 'pdf':
            buffer = generate_profit_report_pdf(company)
            response = HttpResponse(buffer, content_type='application/pdf')
            filename = f'rapport_benefices_{datetime.now().strftime("%Y%m%d_%H%M%S")}.pdf'
        else:
            buffer = generate_profit_report_excel(company)
            response = HttpResponse(
                buffer,
                content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
            )
            filename = f'rapport_benefices_{datetime.now().strftime("%Y%m%d_%H%M%S")}.xlsx'

        response['Content-Disposition'] = f'attachment; filename="{filename}"'
        log_event(request, 'report.export_profit', target=None, metadata={'format': export_format, 'filename': filename})
        return response
    except Exception as e:
        logger.exception(f"Erreur rapport bénéfices: {e}")
        return Response({'error': str(e)}, status=500)


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def benefices_acces(request):
    """État de l'accès au tableau des bénéfices (admin ? PIN défini ? déverrouillé ?).
    Pose aussi le cookie CSRF, nécessaire aux POST de saisie du PIN."""
    from django.middleware.csrf import get_token
    from .benefices_acces import etat
    get_token(request)
    return Response(etat(request))


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def benefices_deverrouiller(request):
    from .benefices_acces import AccesRefuse, deverrouiller
    try:
        res = deverrouiller(request, str(request.data.get('pin', '')))
    except AccesRefuse as e:
        log_event(request, 'benefices.pin_refuse', target=None, metadata={'raison': e.raison})
        return _refus_benefices(e)
    log_event(request, 'benefices.deverrouille', target=None, metadata={})
    return Response(res)


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def benefices_verrouiller(request):
    from .benefices_acces import verrouiller
    return Response(verrouiller(request))


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def benefices_definir_pin(request):
    """Premier PIN de l'entreprise, ou changement (PIN actuel exigé)."""
    from .benefices_acces import AccesRefuse, definir_pin
    d = request.data
    try:
        res = definir_pin(request, str(d.get('pin', '')), str(d.get('confirmation', '')),
                          actuel=str(d.get('pin_actuel', '')) if d.get('pin_actuel') is not None else None)
    except AccesRefuse as e:
        log_event(request, 'benefices.pin_change_refuse', target=None, metadata={'raison': e.raison})
        return _refus_benefices(e)
    log_event(request, 'benefices.pin_defini', target=None, metadata={})
    return Response(res)


####################
# Codes de Prix API #
####################
class CodePrixViewSet(TenantFilterMixin, viewsets.ModelViewSet):
    """API pour les codes promotionnels (STANDARD, AID, RAMADAN, etc.) — de l'entreprise de
    l'utilisateur + anciens codes partagés (avant : ceux de toutes les entreprises)."""
    queryset = CodePrix.objects.all().order_by('ordre', 'libelle')
    serializer_class = CodePrixSerializer
    # Lecture : tout utilisateur connecté ; écriture : administrateur (codes partagés : super-admin)
    permission_classes = [IsAdminOrReadOnlyAuthenticated]
    ecriture_par_entreprise = True
    filterset_fields = ['is_active', 'is_default']

    def perform_create(self, serializer):
        from .tenant import entreprise_de
        obj = serializer.save(company=entreprise_de(self.request))
        try:
            log_event(self.request, 'codeprix.create', target=obj, metadata={'code': obj.code})
        except Exception:
            pass

    def perform_update(self, serializer):
        obj = serializer.save()
        try:
            log_event(self.request, 'codeprix.update', target=obj, metadata={'code': obj.code})
        except Exception:
            pass

#####################
# Types de Prix API #
#####################
class TypePrixViewSet(TenantFilterMixin, viewsets.ModelViewSet):
    """Types de prix de l'entreprise de l'utilisateur + anciens types partagés
    (avant : ceux de toutes les entreprises)."""
    queryset = TypePrix.objects.all().order_by('ordre', 'libelle')
    serializer_class = TypePrixSerializer
    # Lecture : tout utilisateur connecté (mobile) ; modification : administrateurs seulement
    permission_classes = [IsAdminOrReadOnlyAuthenticated]
    ecriture_par_entreprise = True   # l'administrateur d'entreprise écrit ses propres types
    filterset_fields = ['is_active', 'is_default']

    def partial_update(self, request, *args, **kwargs):
        """Étoile « par défaut » sur un ancien type partagé (ex. DETAIL) par un administrateur
        d'entreprise : on ne modifie pas le type partagé, on retire seulement le défaut propre
        à l'entreprise (le type partagé redevient alors le défaut affiché)."""
        from .tenant import entreprise_de
        if (not request.user.is_superuser and set(request.data.keys()) == {'is_default'}
                and request.data.get('is_default') in (True, 'true', 'True', 1, '1')):
            instance = self.get_queryset().filter(pk=kwargs.get('pk')).first()
            if instance is not None and instance.company_id is None and instance.is_default:
                company = entreprise_de(request)
                if company is not None:
                    TypePrix.objects.filter(company=company, is_default=True).update(is_default=False)
                return Response(self.get_serializer(instance).data)
        return super().partial_update(request, *args, **kwargs)

    def destroy(self, request, *args, **kwargs):
        """Refus clair (400) si le type est encore utilisé par des prix (avant : 500 ProtectedError)."""
        from django.db.models import ProtectedError
        instance = self.get_object()
        nb_prix = instance.prix.count()
        nb_clients = instance.clients.count()
        if nb_prix:
            utilise = f"{nb_prix} prix" + (f" et {nb_clients} client(s)" if nb_clients else "")
            return Response({'error': (
                f"Ce type de prix est utilisé par {utilise}. Pour corriger : désactivez-le "
                "(bouton œil) au lieu de le supprimer, ou supprimez d'abord ses prix.")},
                status=status.HTTP_400_BAD_REQUEST)
        try:
            return super().destroy(request, *args, **kwargs)
        except ProtectedError:
            return Response({'error': (
                "Ce type de prix est encore utilisé. Pour corriger : désactivez-le "
                "(bouton œil) au lieu de le supprimer.")}, status=status.HTTP_400_BAD_REQUEST)

    def perform_create(self, serializer):
        from .tenant import entreprise_de
        obj = serializer.save(company=entreprise_de(self.request))
        try:
            log_event(self.request, 'typeprix.create', target=obj, metadata={'code': obj.code})
        except Exception:
            pass

    def perform_update(self, serializer):
        from .tenant import entreprise_de
        obj = serializer.save()
        if obj.is_default and obj.company_id is None:
            # Ancien type partagé choisi par défaut : il remplace le type par défaut propre à
            # l'entreprise (TypePrix.save ne retire le défaut que dans la même entreprise).
            company = entreprise_de(self.request)
            if company is not None:
                TypePrix.objects.filter(company=company, is_default=True).update(is_default=False)
        try:
            log_event(self.request, 'typeprix.update', target=obj, metadata={'code': obj.code})
        except Exception:
            pass

#####################
# Prix Produits API #
#####################
class PrixProduitViewSet(viewsets.ModelViewSet):
    queryset = PrixProduit.objects.select_related(
        'produit', 'produit__currency', 'produit__company', 'code_prix', 'type_prix', 'currency'
    ).order_by('produit', 'code_prix__ordre', 'type_prix__ordre')
    serializer_class = PrixProduitSerializer
    permission_classes = [IsAuthenticated]
    filterset_fields = ['produit', 'code_prix', 'type_prix', 'is_active']

    def get_queryset(self):
        # Prix des produits de l'entreprise (avant : les prix de toutes les entreprises)
        from .tenant import filtrer
        return filtrer(super().get_queryset(), self.request, 'produit__company')

    def _verifier_entreprise(self, serializer):
        """Refuse un produit, un type ou un code de prix d'une autre entreprise."""
        from rest_framework.exceptions import ValidationError
        from .tenant import entreprise_de, filtrer
        data = serializer.validated_data
        company = entreprise_de(self.request)
        produit = data.get('produit')
        if produit is not None and not filtrer(Produit.objects.filter(pk=produit.pk), self.request).exists():
            raise ValidationError({'produit': 'Produit introuvable'})
        if self.request.user.is_superuser:
            return
        for champ, modele in (('type_prix', TypePrix), ('code_prix', CodePrix)):
            obj = data.get(champ)
            if obj is not None and not modele.pour_entreprise(company).filter(pk=obj.pk).exists():
                raise ValidationError({champ: 'Introuvable'})

    def perform_create(self, serializer):
        self._verifier_entreprise(serializer)
        obj = serializer.save()
        try:
            log_event(self.request, 'prixproduit.create', target=obj,
                     metadata={'produit': obj.produit.id, 'type_prix': obj.type_prix.code, 'prix': str(obj.prix)})
        except Exception:
            pass

    def perform_update(self, serializer):
        self._verifier_entreprise(serializer)
        obj = serializer.save()
        try:
            log_event(self.request, 'prixproduit.update', target=obj,
                     metadata={'produit': obj.produit.id, 'type_prix': obj.type_prix.code, 'prix': str(obj.prix)})
        except Exception:
            pass

    def perform_destroy(self, instance):
        produit_id = instance.produit.id
        type_prix_code = instance.type_prix.code
        super().perform_destroy(instance)
        try:
            log_event(self.request, 'prixproduit.delete', target=None,
                     metadata={'produit': produit_id, 'type_prix': type_prix_code})
        except Exception:
            pass


class WelcomeView(APIView):
    """
    API endpoint that logs request metadata and returns a welcome message.
    """
    def get(self, request, format=None):
        # Log request metadata
        logger.info(f"Request received: {request.method} {request.path} from {request.META.get('REMOTE_ADDR', 'unknown')}")

        # Return welcome JSON response
        return Response({
            'message': 'Welcome to the Gestion de Stock API!'
        })


# ==========================================
# VIEWSETS MODULE DE DISTRIBUTION
# ==========================================

class LivreurViewSet(TenantFilterMixin, viewsets.ModelViewSet):
    """
    ViewSet pour gérer les livreurs
    Filtré automatiquement par entreprise
    """
    queryset = Livreur.objects.all().order_by('nom', 'prenom')
    serializer_class = LivreurSerializer
    permission_classes = [IsAuthenticated]

    @action(detail=False, methods=['get'])
    def disponibles(self, request):
        """Retourne les livreurs disponibles"""
        livreurs = self.get_queryset().filter(is_active=True, is_disponible=True)
        serializer = self.get_serializer(livreurs, many=True)
        return Response(serializer.data)

    @action(detail=True, methods=['post'])
    def marquer_disponible(self, request, pk=None):
        """Marque un livreur comme disponible"""
        livreur = self.get_object()
        livreur.is_disponible = True
        livreur.save()
        return Response({'status': 'Livreur marqué comme disponible'})

    @action(detail=True, methods=['post'])
    def marquer_indisponible(self, request, pk=None):
        """Marque un livreur comme indisponible"""
        livreur = self.get_object()
        livreur.is_disponible = False
        livreur.save()
        return Response({'status': 'Livreur marqué comme indisponible'})

    @action(detail=True, methods=['get'])
    def historique(self, request, pk=None):
        """Retourne l'historique des tournées du livreur"""
        livreur = self.get_object()
        tournees = livreur.tournees.all().order_by('-date')[:20]
        serializer = TourneeListSerializer(tournees, many=True)
        return Response(serializer.data)


class TourneeViewSet(TenantFilterMixin, viewsets.ModelViewSet):
    """
    ViewSet pour gérer les tournées de livraison
    Filtré automatiquement par entreprise
    """
    queryset = Tournee.objects.all().order_by('-date', '-created_at')
    permission_classes = [IsAuthenticated]

    def get_serializer_class(self):
        """Utiliser TourneeListSerializer pour la liste, TourneeSerializer pour le détail"""
        if self.action == 'list':
            return TourneeListSerializer
        return TourneeSerializer

    @action(detail=False, methods=['get'])
    def today(self, request):
        """Retourne les tournées du jour"""
        from django.utils import timezone
        today = timezone.now().date()
        tournees = self.get_queryset().filter(date=today)
        serializer = TourneeListSerializer(tournees, many=True)
        return Response(serializer.data)

    @action(detail=False, methods=['get'])
    def en_cours(self, request):
        """Retourne les tournées en cours"""
        tournees = self.get_queryset().filter(statut='en_cours')
        serializer = TourneeListSerializer(tournees, many=True)
        return Response(serializer.data)

    @action(detail=True, methods=['post'])
    def demarrer(self, request, pk=None):
        """Démarre une tournée"""
        from django.utils import timezone
        tournee = self.get_object()

        if tournee.statut != 'planifiee':
            return Response(
                {'error': 'Seules les tournées planifiées peuvent être démarrées'},
                status=400
            )

        tournee.statut = 'en_cours'
        tournee.heure_depart_reelle = timezone.now().time()
        tournee.save()

        # Marquer le livreur comme indisponible
        if tournee.livreur:
            tournee.livreur.is_disponible = False
            tournee.livreur.save()

        return Response({'status': 'Tournée démarrée'})

    @action(detail=True, methods=['post'])
    def terminer(self, request, pk=None):
        """Termine une tournée"""
        from django.utils import timezone
        tournee = self.get_object()

        if tournee.statut != 'en_cours':
            return Response(
                {'error': 'Seules les tournées en cours peuvent être terminées'},
                status=400
            )

        tournee.statut = 'terminee'
        tournee.heure_retour_reelle = timezone.now().time()
        tournee.save()

        # Marquer le livreur comme disponible
        if tournee.livreur:
            tournee.livreur.is_disponible = True
            tournee.livreur.save()

        return Response({
            'status': 'Tournée terminée',
            'taux_reussite': tournee.get_taux_reussite()
        })

    @action(detail=True, methods=['post'])
    def annuler(self, request, pk=None):
        """Annule une tournée"""
        tournee = self.get_object()

        if tournee.statut == 'terminee':
            return Response(
                {'error': 'Une tournée terminée ne peut pas être annulée'},
                status=400
            )

        tournee.statut = 'annulee'
        tournee.save()

        # Marquer le livreur comme disponible
        if tournee.livreur:
            tournee.livreur.is_disponible = True
            tournee.livreur.save()

        return Response({'status': 'Tournée annulée'})

    @action(detail=True, methods=['get'])
    def feuille_route(self, request, pk=None):
        """Retourne la feuille de route imprimable"""
        tournee = self.get_object()
        serializer = TourneeSerializer(tournee)
        return Response(serializer.data)

    @action(detail=False, methods=['get'])
    def historique_complet(self, request):
        """Retourne l'historique complet des tournées avec livreurs, ventes et arrêts"""
        from django.utils import timezone
        from decimal import Decimal

        # Filtres
        date_debut = request.GET.get('date_debut')
        date_fin = request.GET.get('date_fin')
        livreur_id = request.GET.get('livreur_id')
        statut = request.GET.get('statut')

        # Query de base
        tournees = self.get_queryset()

        # Appliquer les filtres
        if date_debut:
            tournees = tournees.filter(date__gte=date_debut)
        if date_fin:
            tournees = tournees.filter(date__lte=date_fin)
        if livreur_id:
            tournees = tournees.filter(livreur_id=livreur_id)
        if statut:
            tournees = tournees.filter(statut=statut)

        # Limiter aux 100 dernières tournées par défaut
        tournees = tournees.select_related('livreur', 'warehouse', 'code_prix').prefetch_related(
            'arrets__vente',
            'arrets__vente__lignes',
            'arrets__vente__client',
            'arrets__bon_livraison'
        )[:100]

        # Construire la réponse
        data = []
        for tournee in tournees:
            # Calculer les statistiques de la tournée
            arrets = tournee.arrets.all()
            total_arrets = arrets.count()
            arrets_livres = arrets.filter(statut='livre').count()
            arrets_echec = arrets.filter(statut='echec').count()
            arrets_en_attente = arrets.filter(statut='en_attente').count()

            # Calculer le total des ventes
            total_ventes = Decimal('0')
            ventes_list = []

            for arret in arrets:
                if arret.vente:
                    vente = arret.vente
                    total_ventes += vente.total_ttc
                    ventes_list.append({
                        'id': vente.id,
                        'numero': vente.numero,
                        'client': {
                            'id': vente.client.id,
                            'nom': vente.client.nom,
                            'prenom': vente.client.prenom,
                            'telephone': vente.client.telephone
                        } if vente.client else None,
                        'date_vente': vente.date_vente.isoformat(),
                        'total_ttc': float(vente.total_ttc),
                        'type_paiement': vente.type_paiement,
                        'statut': vente.statut,
                        'statut_arret': arret.statut
                    })

            tournee_data = {
                'id': tournee.id,
                'numero': tournee.numero_tournee,
                'date': tournee.date_tournee.isoformat() if tournee.date_tournee else None,
                'statut': tournee.statut,
                'livreur': {
                    'id': tournee.livreur.id,
                    'nom': tournee.livreur.nom,
                    'prenom': tournee.livreur.prenom,
                    'telephone': tournee.livreur.telephone,
                    'vehicule_type': tournee.livreur.vehicule_type,
                    'immatriculation': tournee.livreur.immatriculation
                } if tournee.livreur else None,
                'warehouse': {
                    'id': tournee.warehouse.id,
                    'name': tournee.warehouse.name
                } if tournee.warehouse else None,
                'code_prix': {
                    'id': tournee.code_prix.id,
                    'code': tournee.code_prix.code,
                    'nom': tournee.code_prix.nom
                } if tournee.code_prix else None,
                'heure_depart_prevue': tournee.heure_depart_prevue.isoformat() if tournee.heure_depart_prevue else None,
                'heure_depart_reelle': tournee.heure_depart_reelle.isoformat() if tournee.heure_depart_reelle else None,
                'heure_retour_prevue': tournee.heure_retour_prevue.isoformat() if tournee.heure_retour_prevue else None,
                'heure_retour_reelle': tournee.heure_retour_reelle.isoformat() if tournee.heure_retour_reelle else None,
                'distance_km': float(tournee.distance_km) if tournee.distance_km else None,
                'commentaire': tournee.commentaire,
                'statistiques': {
                    'total_arrets': total_arrets,
                    'arrets_livres': arrets_livres,
                    'arrets_echec': arrets_echec,
                    'arrets_en_attente': arrets_en_attente,
                    'taux_reussite': tournee.get_taux_reussite(),
                    'total_ventes': float(total_ventes)
                },
                'ventes': ventes_list,
                'created_at': tournee.created_at.isoformat(),
                'updated_at': tournee.updated_at.isoformat()
            }

            data.append(tournee_data)

        return Response({
            'count': len(data),
            'results': data
        })


class ArretLivraisonViewSet(TenantFilterMixin, viewsets.ModelViewSet):
    """
    ViewSet pour gérer les arrêts de livraison
    Filtré automatiquement par entreprise
    """
    queryset = ArretLivraison.objects.all().order_by('tournee', 'ordre')
    serializer_class = ArretLivraisonSerializer
    permission_classes = [IsAuthenticated]

    @action(detail=True, methods=['post'])
    def marquer_livre(self, request, pk=None):
        """Marque un arrêt comme livré"""
        from django.utils import timezone
        arret = self.get_object()

        arret.statut = 'livre'
        if not arret.heure_arrivee:
            arret.heure_arrivee = timezone.now().time()
        if not arret.heure_depart:
            arret.heure_depart = timezone.now().time()

        # Récupérer les données de la requête
        arret.nom_recepteur = request.data.get('nom_recepteur', '')
        arret.signature_client = request.data.get('signature_client', '')
        arret.commentaire = request.data.get('commentaire', '')
        arret.photo_livraison = request.data.get('photo_livraison', '')

        arret.save()

        # Mettre à jour le bon de livraison si présent
        if arret.bon_livraison:
            arret.bon_livraison.statut = 'livre'
            arret.bon_livraison.date_livraison = timezone.now().date()
            arret.bon_livraison.save()

        return Response({'status': 'Arrêt marqué comme livré'})

    @action(detail=True, methods=['post'])
    def marquer_echec(self, request, pk=None):
        """Marque un arrêt comme échoué"""
        from django.utils import timezone
        arret = self.get_object()

        arret.statut = 'echec'
        if not arret.heure_arrivee:
            arret.heure_arrivee = timezone.now().time()
        if not arret.heure_depart:
            arret.heure_depart = timezone.now().time()

        arret.raison_echec = request.data.get('raison_echec', '')
        arret.commentaire = request.data.get('commentaire', '')

        arret.save()

        return Response({'status': 'Arrêt marqué comme échoué'})

    @action(detail=True, methods=['post'])
    def reporter(self, request, pk=None):
        """Reporte un arrêt à une autre tournée"""
        arret = self.get_object()

        arret.statut = 'reporte'
        arret.commentaire = request.data.get('commentaire', 'Reporté')
        arret.save()

        return Response({'status': 'Arrêt reporté'})

    @action(detail=False, methods=['get'])
    def par_tournee(self, request):
        """Retourne les arrêts d'une tournée spécifique"""
        tournee_id = request.query_params.get('tournee_id')
        if not tournee_id:
            return Response({'error': 'tournee_id requis'}, status=400)

        arrets = self.get_queryset().filter(tournee_id=tournee_id).order_by('ordre')
        serializer = self.get_serializer(arrets, many=True)
        return Response(serializer.data)


# ==========================================
# VIEWSETS CONDITIONNEMENT
# ==========================================

class ConditionnementViewSet(TenantFilterMixin, viewsets.ModelViewSet):
    """ViewSet pour la gestion du conditionnement des produits"""
    queryset = Conditionnement.objects.all()
    serializer_class = ConditionnementSerializer
    permission_classes = [IsAuthenticated]
    pagination_class = None

    def get_queryset(self):
        qs = super().get_queryset()
        # Filtrer par produit si spécifié
        produit_id = self.request.query_params.get('produit_id')
        if produit_id:
            qs = qs.filter(produit_id=produit_id)
        return qs.select_related('produit')

    @action(detail=False, methods=['get'])
    def par_produit(self, request):
        """Retourne le conditionnement d'un produit spécifique"""
        produit_id = request.query_params.get('produit_id')
        if not produit_id:
            return Response({'error': 'produit_id requis'}, status=400)

        conditionnement = self.get_queryset().filter(
            produit_id=produit_id,
            is_active=True
        ).first()

        if conditionnement:
            serializer = self.get_serializer(conditionnement)
            return Response(serializer.data)
        return Response({'detail': 'Aucun colisage trouvé'}, status=404)


# ==========================================
# VIEWSETS PROMOTIONS
# ==========================================

class PromotionViewSet(TenantFilterMixin, viewsets.ModelViewSet):
    """ViewSet complet pour la gestion des promotions"""
    queryset = Promotion.objects.all()
    permission_classes = [IsAuthenticated]
    pagination_class = None

    def get_serializer_class(self):
        if self.action == 'list':
            return PromotionListSerializer
        return PromotionSerializer

    def get_queryset(self):
        qs = super().get_queryset()

        # Filtres
        statut = self.request.query_params.get('statut')
        if statut:
            qs = qs.filter(statut=statut)

        type_promo = self.request.query_params.get('type_promotion')
        if type_promo:
            qs = qs.filter(type_promotion=type_promo)

        produit_id = self.request.query_params.get('produit_id')
        if produit_id:
            qs = qs.filter(produit_id=produit_id)

        categorie_id = self.request.query_params.get('categorie_id')
        if categorie_id:
            qs = qs.filter(categorie_id=categorie_id)

        # Filtre par validité
        actives_only = self.request.query_params.get('actives_only')
        if actives_only == 'true':
            from django.utils import timezone
            now = timezone.now()
            qs = qs.filter(
                statut='active',
                date_debut__lte=now,
                date_fin__gte=now
            )

        return qs.select_related('produit', 'categorie', 'currency', 'created_by')

    def perform_create(self, serializer):
        # Récupérer la company de l'utilisateur
        company = getattr(self.request, 'company', None)
        obj = serializer.save(created_by=self.request.user, company=company)
        try:
            log_event(self.request, 'promotion.create', target=obj,
                     metadata={'id': obj.id, 'code': obj.code})
        except Exception:
            pass

    def perform_update(self, serializer):
        obj = serializer.save()
        try:
            log_event(self.request, 'promotion.update', target=obj,
                     metadata={'id': obj.id, 'code': obj.code})
        except Exception:
            pass

    def perform_destroy(self, instance):
        promo_id = instance.id
        promo_code = instance.code
        super().perform_destroy(instance)
        try:
            log_event(self.request, 'promotion.delete', target=None,
                     metadata={'id': promo_id, 'code': promo_code})
        except Exception:
            pass

    @action(detail=True, methods=['post'])
    def activer(self, request, pk=None):
        """Active une promotion"""
        promotion = self.get_object()
        if promotion.statut in ['brouillon', 'planifiee']:
            promotion.statut = 'active'
            promotion.save()
            return Response({'status': 'Promotion activée', 'statut': promotion.statut})
        return Response({'error': 'Seules les promotions en brouillon ou planifiées peuvent être activées'}, status=400)

    @action(detail=True, methods=['post'])
    def suspendre(self, request, pk=None):
        """Suspend une promotion active"""
        promotion = self.get_object()
        if promotion.statut == 'active':
            promotion.statut = 'suspendue'
            promotion.save()
            return Response({'status': 'Promotion suspendue', 'statut': promotion.statut})
        return Response({'error': 'Seules les promotions actives peuvent être suspendues'}, status=400)

    @action(detail=True, methods=['post'])
    def reprendre(self, request, pk=None):
        """Reprend une promotion suspendue"""
        promotion = self.get_object()
        if promotion.statut == 'suspendue':
            promotion.statut = 'active'
            promotion.save()
            return Response({'status': 'Promotion reprise', 'statut': promotion.statut})
        return Response({'error': 'Seules les promotions suspendues peuvent être reprises'}, status=400)

    @action(detail=True, methods=['post'])
    def dupliquer(self, request, pk=None):
        """Duplique une promotion existante"""
        promotion = self.get_object()

        # Créer une copie
        nouveau_code = f"{promotion.code}-COPIE"
        counter = 1
        while Promotion.objects.filter(code=nouveau_code).exists():
            nouveau_code = f"{promotion.code}-COPIE-{counter}"
            counter += 1

        nouvelle_promo = Promotion.objects.create(
            company=promotion.company,
            code=nouveau_code,
            nom=f"Copie de {promotion.nom}",
            description=promotion.description,
            type_promotion=promotion.type_promotion,
            valeur_pourcentage=promotion.valeur_pourcentage,
            valeur_fixe=promotion.valeur_fixe,
            prix_special=promotion.prix_special,
            quantite_achat=promotion.quantite_achat,
            quantite_offerte=promotion.quantite_offerte,
            unite_application=promotion.unite_application,
            currency=promotion.currency,
            produit=promotion.produit,
            categorie=promotion.categorie,
            date_debut=promotion.date_debut,
            date_fin=promotion.date_fin,
            quantite_minimum=promotion.quantite_minimum,
            quantite_maximum=promotion.quantite_maximum,
            conditionnement_minimum=promotion.conditionnement_minimum,
            carton_complet_requis=promotion.carton_complet_requis,
            est_cumulable=promotion.est_cumulable,
            priorite=promotion.priorite,
            usage_maximum=promotion.usage_maximum,
            usage_par_client=promotion.usage_par_client,
            statut='brouillon',
            created_by=request.user
        )

        # Copier les types de prix éligibles
        nouvelle_promo.types_prix_eligibles.set(promotion.types_prix_eligibles.all())

        serializer = PromotionSerializer(nouvelle_promo)
        return Response(serializer.data, status=201)

    @action(detail=False, methods=['post'])
    def simuler(self, request):
        """Simule l'application d'une promotion"""
        serializer = PromotionSimulationSerializer(data=request.data)
        if serializer.is_valid():
            result = serializer.get_simulation_result()
            return Response(result)
        return Response(serializer.errors, status=400)

    @action(detail=False, methods=['get'])
    def stats(self, request):
        """Statistiques des promotions"""
        from django.utils import timezone
        from django.db.models import Count, Sum

        now = timezone.now()
        qs = self.get_queryset()

        stats = {
            'total': qs.count(),
            'par_statut': {},
            'par_type': {},
            'actives_actuellement': qs.filter(
                statut='active',
                date_debut__lte=now,
                date_fin__gte=now
            ).count(),
            'expirees_ce_mois': qs.filter(
                date_fin__year=now.year,
                date_fin__month=now.month,
                statut='expiree'
            ).count(),
            'usages_total': qs.aggregate(total=Sum('usage_actuel'))['total'] or 0
        }

        # Stats par statut
        for statut, label in Promotion.STATUT_CHOICES:
            stats['par_statut'][statut] = qs.filter(statut=statut).count()

        # Stats par type
        for type_promo, label in Promotion.TYPE_PROMOTION:
            stats['par_type'][type_promo] = qs.filter(type_promotion=type_promo).count()

        return Response(stats)

    @action(detail=False, methods=['get'])
    def applicables(self, request):
        """Retourne les promotions applicables à un produit donné"""
        produit_id = request.query_params.get('produit_id')
        if not produit_id:
            return Response({'error': 'produit_id requis'}, status=400)

        try:
            produit = Produit.objects.get(id=produit_id)
        except Produit.DoesNotExist:
            return Response({'error': 'Produit non trouvé'}, status=404)

        from django.utils import timezone
        now = timezone.now()

        promotions_applicables = []
        # Les promotions actives sont applicables même si date_debut est dans le futur
        # (activation manuelle anticipée). Seule la date_fin doit être respectée.
        promotions = self.get_queryset().filter(
            statut='active',
            date_fin__gte=now
        )

        client_id = request.query_params.get('client_id') or None
        for promo in promotions:
            if promo.is_applicable_to_product(produit) and not promo.usage_epuise(client_id):
                promotions_applicables.append(promo)

        serializer = PromotionListSerializer(promotions_applicables, many=True)
        return Response(serializer.data)

    @action(detail=False, methods=['post'])
    def calculer_prix(self, request):
        """
        Calcule le prix avec promotion pour un produit et une quantité donnée.
        Retourne la meilleure promotion applicable.
        Utilise le prix de PrixProduit (CodePrix par défaut + TypePrix du client) si disponible.
        """
        produit_id = request.data.get('produit_id')
        quantite = int(request.data.get('quantite', 1))
        client_id = request.data.get('client_id')
        type_prix_id = request.data.get('type_prix_id')  # Optionnel: TypePrix sélectionné

        if not produit_id:
            return Response({'error': 'produit_id requis'}, status=400)

        from .tenant import entreprise_de, filtrer
        company = entreprise_de(request)
        try:
            produit = filtrer(Produit.objects.all(), request).get(id=produit_id)
        except (Produit.DoesNotExist, ValueError):
            return Response({'error': 'Produit non trouvé'}, status=404)

        # Résolution du prix: PrixProduit (CodePrix défaut + TypePrix) → fallback prixU
        prix_original = produit.prixU or Decimal('0')

        # Essayer de récupérer le prix du CodePrix par défaut (de l'entreprise)
        code_prix_defaut = CodePrix.get_default(company)
        type_prix_client = None

        # Récupérer le type_prix du client ou celui envoyé
        if type_prix_id:
            try:
                type_prix_client = TypePrix.pour_entreprise(company).get(id=type_prix_id)
            except (TypePrix.DoesNotExist, ValueError):
                pass
        elif client_id:
            try:
                client = filtrer(Client.objects.all(), request).get(id=client_id)
                type_prix_client = client.type_prix
            except (Client.DoesNotExist, ValueError):
                pass

        # Si pas de type_prix, utiliser le défaut
        if not type_prix_client:
            type_prix_client = TypePrix.get_default(company)

        # Chercher le prix dans PrixProduit
        if code_prix_defaut and type_prix_client:
            prix_produit = PrixProduit.objects.filter(
                produit=produit,
                code_prix=code_prix_defaut,
                type_prix=type_prix_client,
                is_active=True
            ).first()

            if prix_produit:
                prix_original = prix_produit.prix
                print(f"[CALCULER_PRIX] Prix de PrixProduit: {prix_original} (CodePrix: {code_prix_defaut.code}, TypePrix: {type_prix_client.code})")

        prix_total_original = prix_original * quantite

        from django.utils import timezone
        now = timezone.now()

        # DEBUG: Info sur l'utilisateur et company
        print(f"\n[CALCULER_PRIX DEBUG]")
        print(f"  User: {self.request.user.username}")
        print(f"  Is staff: {self.request.user.is_staff}")
        print(f"  Request company: {getattr(self.request, 'company', None)}")

        # Promotions applicables : celles de l'entreprise du PRODUIT + celles sans entreprise.
        # (Avant : toutes les entreprises, « pour debug » : la promo d'une société s'appliquait
        # aux ventes d'une autre.)
        # Les promotions actives sont applicables même si date_debut est dans le futur
        # (activation manuelle anticipée). Seule la date_fin doit être respectée.
        from django.db.models import Q as _Q
        promotions = Promotion.objects.filter(
            _Q(company_id=produit.company_id) | _Q(company__isnull=True),
            statut='active',
            date_fin__gte=now
        ).order_by('-priorite')

        print(f"  Produit ID: {produit_id}, Quantité: {quantite}")
        print(f"  Promotions actives trouvées (TOUTES): {promotions.count()}")
        for p in promotions:
            print(f"    - {p.code} (produit={p.produit_id}, categorie={p.categorie_id}, company={p.company_id})")

        meilleure_promo = None
        meilleur_prix = prix_total_original
        meilleure_economie = Decimal('0')
        quantite_offerte = 0
        details_offre = None

        # Liste pour stocker les raisons de rejet (debug)
        rejets = []

        for promo in promotions:
            print(f"[CALCULER_PRIX] Test promo {promo.code}...")
            rejets.append(f"Promo {promo.code}:")

            is_applicable = promo.is_applicable_to_product(produit)
            print(f"  - is_applicable_to_product: {is_applicable}")
            if not is_applicable:
                rejets.append(f"  ✗ is_applicable_to_product=False (promo.produit={promo.produit_id}, promo.categorie={promo.categorie_id})")
                continue

            print(f"  - quantite_minimum: {promo.quantite_minimum} (demandé: {quantite})")
            if quantite < promo.quantite_minimum:
                rejets.append(f"  ✗ quantite_minimum={promo.quantite_minimum} > quantite={quantite}")
                continue

            # Vérifier les limites d'usage (« Usage max » et « Usage par client ») :
            # une promotion épuisée ne s'applique plus
            if promo.usage_epuise(client_id or None):
                rejets.append("  ✗ usage maximum (global ou par client) atteint")
                continue

            # Calculer le prix avec cette promo
            if promo.type_promotion in ['achetez_x_payez_y', 'achetez_x_offert_y']:
                offre = promo.calculer_offre_speciale(quantite)
                # Pour les deux types, on paie seulement quantite_a_payer
                prix_avec_promo = prix_original * offre['quantite_a_payer']
                quantite_offerte_temp = offre.get('quantite_gratuite', 0)
            else:
                prix_avec_promo = promo.calculer_prix_promotion(prix_original, quantite)
                quantite_offerte_temp = 0

            economie = prix_total_original - prix_avec_promo

            # Garder la meilleure économie (si cumul non autorisé)
            if economie > meilleure_economie:
                meilleure_economie = economie
                meilleur_prix = prix_avec_promo
                meilleure_promo = promo
                if promo.type_promotion in ['achetez_x_payez_y', 'achetez_x_offert_y']:
                    details_offre = promo.calculer_offre_speciale(quantite)
                    quantite_offerte = details_offre.get('quantite_gratuite', 0)
                else:
                    quantite_offerte = 0
                    details_offre = None

        result = {
            'produit_id': produit.id,
            'produit_designation': produit.designation,
            'quantite': quantite,
            'prix_unitaire_original': float(prix_original),
            'prix_total_original': float(prix_total_original),
            'prix_total_avec_promo': float(meilleur_prix),
            'economie_montant': float(meilleure_economie),
            'economie_pourcentage': float((meilleure_economie / prix_total_original * 100)) if prix_total_original > 0 else 0,
            'quantite_offerte': quantite_offerte,
            'promotion': None,
            '_debug_promotions_count': promotions.count(),
            '_debug_user': self.request.user.username,
            '_debug_company': str(getattr(self.request, 'company', None)),
            '_debug_rejets': rejets,
            'details_offre': details_offre
        }

        if meilleure_promo:
            result['promotion'] = {
                'id': meilleure_promo.id,
                'code': meilleure_promo.code,
                'nom': meilleure_promo.nom,
                'type': meilleure_promo.type_promotion,
                'type_display': meilleure_promo.get_type_promotion_display()
            }

        return Response(result)


class PromotionUsageViewSet(viewsets.ReadOnlyModelViewSet):
    """ViewSet pour consulter l'historique d'utilisation des promotions"""
    queryset = PromotionUsage.objects.all()
    serializer_class = PromotionUsageSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        qs = super().get_queryset()

        promotion_id = self.request.query_params.get('promotion_id')
        if promotion_id:
            qs = qs.filter(promotion_id=promotion_id)

        client_id = self.request.query_params.get('client_id')
        if client_id:
            qs = qs.filter(client_id=client_id)

        return qs.select_related('promotion', 'client', 'vente').order_by('-date_utilisation')

    @action(detail=False, methods=['get'])
    def par_promotion(self, request):
        """Retourne les statistiques d'usage par promotion"""
        from django.db.models import Count, Sum

        stats = self.get_queryset().values(
            'promotion__id', 'promotion__code', 'promotion__nom'
        ).annotate(
            nombre_usages=Count('id'),
            economie_totale=Sum('montant_economise')
        ).order_by('-nombre_usages')

        return Response(list(stats))

    @action(detail=False, methods=['get'])
    def par_client(self, request):
        """Retourne les statistiques d'usage par client"""
        from django.db.models import Count, Sum

        stats = self.get_queryset().values(
            'client__id', 'client__nom', 'client__prenom'
        ).annotate(
            nombre_usages=Count('id'),
            economie_totale=Sum('montant_economise')
        ).order_by('-economie_totale')

        return Response(list(stats))


# ==========================================
# VIEWSETS SECTEURS
# ==========================================

class SecteurViewSet(TenantFilterMixin, viewsets.ModelViewSet):
    """ViewSet pour la gestion des secteurs géographiques/commerciaux"""
    queryset = Secteur.objects.all().order_by('nom')
    serializer_class = SecteurSerializer
    # Lecture : tout utilisateur connecté (mobile) ; modification : administrateurs seulement
    permission_classes = [IsAdminOrReadOnlyAuthenticated]
    ecriture_par_entreprise = True   # l'administrateur d'entreprise écrit ses propres secteurs
    pagination_class = None

    def get_queryset(self):
        qs = super().get_queryset()

        # Filtre par statut actif
        is_active = self.request.query_params.get('is_active')
        if is_active is not None:
            qs = qs.filter(is_active=is_active.lower() == 'true')

        return qs

    def perform_create(self, serializer):
        # Associer automatiquement la company de l'utilisateur
        company = getattr(self.request, 'company', None)
        obj = serializer.save(company=company)
        try:
            log_event(self.request, 'secteur.create', target=obj,
                     metadata={'id': obj.id, 'code': obj.code, 'nom': obj.nom})
        except Exception:
            pass

    def perform_update(self, serializer):
        obj = serializer.save()
        try:
            log_event(self.request, 'secteur.update', target=obj,
                     metadata={'id': obj.id, 'code': obj.code, 'nom': obj.nom})
        except Exception:
            pass

    def perform_destroy(self, instance):
        secteur_id = instance.id
        secteur_code = instance.code
        secteur_nom = instance.nom
        super().perform_destroy(instance)
        try:
            log_event(self.request, 'secteur.delete', target=None,
                     metadata={'id': secteur_id, 'code': secteur_code, 'nom': secteur_nom})
        except Exception:
            pass

    @action(detail=False, methods=['get'])
    def stats(self, request):
        """Statistiques des secteurs"""
        qs = self.get_queryset()
        stats = {
            'total': qs.count(),
            'actifs': qs.filter(is_active=True).count(),
            'inactifs': qs.filter(is_active=False).count(),
        }
        return Response(stats)
