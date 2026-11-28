"""
Serializers pour l'API de distribution mobile
"""
from rest_framework import serializers
from django.utils import timezone
from django.db import models
from .distribution_models import (
    LivreurDistribution, TourneeMobile, ArretTourneeMobile, VenteTourneeMobile,
    LigneVenteTourneeMobile, RapportCaisseMobile, DepenseTourneeMobile, SyncLogMobile,
    CommandeClient, LigneCommandeClient, PlanningHebdomadaire, ClientLivreurHebdo
    # BonLivraisonVan, LigneBonLivraisonVan  # TODO: Models not yet created
)
from .models import Client, Produit, Company, CodePrix, PrixProduit, TypePrix, Warehouse
from django.contrib.auth import get_user_model


def _livreur_du_compte(request):
    """Livreur / prévendeur lié au compte qui envoie la requête (None pour un compte du bureau)."""
    user = getattr(request, 'user', None)
    if user is None or not getattr(user, 'is_authenticated', False):
        return None
    return LivreurDistribution.objects.filter(user=user).first()

User = get_user_model()


class ProduitMobileSerializer(serializers.ModelSerializer):
    """
    Serializer pour les produits - optimisé pour l'application mobile
    Pour la nomenclature complète des produits (pas seulement le stock du van)
    """
    categorie_nom = serializers.CharField(source='categorie.nom', read_only=True)
    unite_mesure_display = serializers.CharField(source='get_unite_mesure_display', read_only=True)
    stock = serializers.SerializerMethodField()
    # Conditionnement : les quantites echangees restent en unites ; l'app mobile
    # peut afficher / saisir en cartons grace a ces deux champs.
    unites_par_carton = serializers.SerializerMethodField()
    cartons_par_colis = serializers.SerializerMethodField()
    # Photo du produit : chemin relatif (/media/...), comme l'endpoint stock_van
    image = serializers.SerializerMethodField()
    # Stock dépôt en cartons, texte court (« 3 ct + 2 u », vide sans colisage carton)
    stock_cartons = serializers.SerializerMethodField()
    # Prix par type de client : {"DETAIL": 120.0, "GROS": 100.0} (types ayant un prix
    # configuré ; dictionnaire vide → l'application utilise prixU)
    prix_par_type = serializers.SerializerMethodField()
    # Promotions en cours : {"DETAIL": {"prix": 99.0, "quantite_min": 1, "promo_code": "P1"}}
    promotions = serializers.SerializerMethodField()

    class Meta:
        model = Produit
        fields = (
            'id', 'reference', 'code_barre', 'designation', 'description', 'image',
            'categorie', 'categorie_nom',
            'prixU', 'prix_par_type', 'promotions', 'unite_mesure', 'unite_mesure_display',
            'stock', 'stock_cartons', 'quantite',
            'unites_par_carton', 'cartons_par_colis',
            'is_active', 'updated_at'
        )

    # Données calculées UNE fois pour toute la liste (contexte fourni par ProduitMobileViewSet) ;
    # sans contexte (produit seul), calcul pour ce produit uniquement.
    def _tarifs(self, obj):
        tarifs = self.context.get('tarifs')
        if tarifs is None:
            from .distribution_prix_stock import TarifsMobile
            tarifs = TarifsMobile(company=obj.company, produits=[obj.id])
        return tarifs

    def get_prix_par_type(self, obj):
        return self._tarifs(obj).prix_par_type(obj)

    def get_promotions(self, obj):
        return self._tarifs(obj).promotions_par_type(obj)

    def get_stock_cartons(self, obj):
        return Produit.format_cartons(self.get_stock(obj), obj.get_unites_par_carton())

    def get_image(self, obj):
        try:
            return obj.image.url if obj.image else None
        except Exception:
            return None

    def get_unites_par_carton(self, obj):
        return obj.get_unites_par_carton()

    def get_cartons_par_colis(self, obj):
        return obj.get_cartons_par_colis()

    def get_stock(self, obj):
        """
        Stock disponible au dépôt pour le prévendeur : somme des entrepôts ACTIFS de son
        entreprise, hors vans (code « van » ou entrepôt rattaché à un livreur) ; seulement le
        dépôt des commandes mobiles s'il est configuré. Plus de repli sur Produit.quantite
        (stock global, vans compris : un produit en rupture au dépôt paraissait disponible).
        """
        stock_map = self.context.get('stock_map')
        if stock_map is None:
            from .distribution_prix_stock import stock_depot_par_produit
            stock_map = stock_depot_par_produit(obj.company, produit_ids=[obj.id])
        return stock_map.get(obj.id, 0)


class ClientMobileSerializer(serializers.ModelSerializer):
    """
    Serializer pour les clients - optimisé pour l'application mobile
    Inclut tous les champs nécessaires pour la synchronisation offline
    """
    lat = serializers.SerializerMethodField()
    lng = serializers.SerializerMethodField()
    visite = serializers.SerializerMethodField()
    ordre_visite = serializers.SerializerMethodField()
    solde_actuel = serializers.SerializerMethodField()
    type_prix_code = serializers.SerializerMethodField()
    type_prix_libelle = serializers.SerializerMethodField()
    updated_at = serializers.SerializerMethodField()

    class Meta:
        model = Client
        fields = (
            'id', 'nom', 'prenom', 'telephone', 'adresse',
            'lat', 'lng', 'visite', 'ordre_visite', 'solde_actuel',
            'type_prix_code', 'type_prix_libelle', 'updated_at'
        )

    def get_lat(self, obj):
        """Coordonnée GPS latitude"""
        if obj.lat is not None:
            return float(obj.lat)
        return None

    def get_lng(self, obj):
        """Coordonnée GPS longitude"""
        if obj.lng is not None:
            return float(obj.lng)
        return None

    def get_visite(self, obj):
        """Statut de visite - géré côté mobile uniquement"""
        return False

    def get_ordre_visite(self, obj):
        """Ordre de visite - défini lors de la création de la tournée"""
        return None

    def get_solde_actuel(self, obj):
        """Solde du compte client"""
        # Retourner le solde initial du client (champ sur le modèle)
        return float(obj.solde) if obj.solde is not None else 0.0

    def get_type_prix_code(self, obj):
        """Code du type de prix (DETAIL, GROS, SUPERETTE, etc.)"""
        if obj.type_prix:
            return obj.type_prix.code
        return 'DETAIL'  # Valeur par défaut

    def get_type_prix_libelle(self, obj):
        """Libellé du type de prix"""
        if obj.type_prix:
            return obj.type_prix.libelle
        return 'Détail'

    def get_updated_at(self, obj):
        """Timestamp de dernière mise à jour"""
        if hasattr(obj, 'updated_at') and obj.updated_at:
            return obj.updated_at.isoformat()
        elif hasattr(obj, 'created_at') and obj.created_at:
            return obj.created_at.isoformat()
        return timezone.now().isoformat()


class LivreurSerializer(serializers.ModelSerializer):
    """Serializer pour LivreurDistribution"""
    username = serializers.SerializerMethodField()
    has_user_account = serializers.SerializerMethodField()
    entrepot_nom = serializers.CharField(source='entrepot.name', read_only=True, allow_null=True)
    tournees_actives_count = serializers.SerializerMethodField()

    # Champs de compatibilité avec l'ancien frontend
    full_name = serializers.CharField(source='nom', read_only=True)
    vehicule_type = serializers.CharField(source='vehicule_marque', read_only=True)
    immatriculation = serializers.CharField(source='vehicule_immatriculation', read_only=True)
    is_disponible = serializers.SerializerMethodField()
    is_active = serializers.SerializerMethodField()

    class Meta:
        model = LivreurDistribution
        fields = [
            'id', 'matricule', 'nom', 'telephone', 'email',
            'vehicule_immatriculation', 'vehicule_marque',
            'statut', 'date_embauche', 'entrepot', 'entrepot_nom',
            'username', 'has_user_account', 'tournees_actives_count',
            'full_name', 'vehicule_type', 'immatriculation', 'is_disponible', 'is_active',
            'created_at', 'updated_at'
        ]
        read_only_fields = ['created_at', 'updated_at']
        # Unicité contrôlée par validate_matricule (message en français, avec le matricule)
        extra_kwargs = {'matricule': {'validators': []}}

    MESSAGE_MATRICULE_EXISTANT = ("Ce matricule existe déjà ({matricule}). Ce livreur est peut-être "
                                  "déjà enregistré : vérifiez la liste des livreurs.")

    def validate_matricule(self, value):
        value = (value or '').strip()
        qs = LivreurDistribution.objects.filter(matricule__iexact=value)
        if self.instance is not None:
            qs = qs.exclude(pk=self.instance.pk)
        if value and qs.exists():
            raise serializers.ValidationError(self.MESSAGE_MATRICULE_EXISTANT.format(matricule=value))
        return value

    def get_username(self, obj):
        return obj.user.username if obj.user else None

    def get_has_user_account(self, obj):
        return obj.user is not None

    def get_is_disponible(self, obj):
        """
        Un livreur est disponible s'il est actif ET n'a aucune tournée en cours ou planifiée
        """
        if obj.statut != 'actif':
            return False
        # Vérifier s'il a des tournées actives (planifiée ou en_cours)
        return self.get_tournees_actives_count(obj) == 0

    def get_is_active(self, obj):
        return obj.statut == 'actif'

    def get_tournees_actives_count(self, obj):
        # Annoté par LivreurViewSet (une seule requête pour la liste) ; sinon une requête
        nb = getattr(obj, 'nb_tournees_actives', None)
        if nb is None:
            nb = obj.tournees_actives().count()
            obj.nb_tournees_actives = nb
        return nb


class LivreurDetailSerializer(LivreurSerializer):
    """Serializer détaillé pour LivreurDistribution"""
    statistiques = serializers.SerializerMethodField()

    class Meta(LivreurSerializer.Meta):
        fields = LivreurSerializer.Meta.fields + ['statistiques']

    def get_statistiques(self, obj):
        from django.db.models import Count, Sum, Avg
        from django.utils import timezone
        from datetime import timedelta

        # Stats des 30 derniers jours
        date_debut = timezone.now().date() - timedelta(days=30)
        tournees = obj.tournees.filter(date_tournee__gte=date_debut)

        return {
            'nb_tournees_30j': tournees.count(),
            'nb_tournees_terminees': tournees.filter(statut='terminee').count(),
            'taux_completion': round(
                tournees.filter(statut='terminee').count() / tournees.count() * 100
                if tournees.count() > 0 else 0, 2
            ),
        }


class ArretTourneeSerializer(serializers.ModelSerializer):
    """Serializer pour ArretTournee"""
    client_nom = serializers.CharField(source='client.nom', read_only=True)
    # Description du client (champ « prénom », ex. « ahmed » pour « MINI market ») : le téléphone
    # l'affiche pour distinguer deux clients de même nom
    client_prenom = serializers.CharField(source='client.prenom', read_only=True, default='')
    client_adresse = serializers.CharField(source='client.adresse', read_only=True)
    client_telephone = serializers.CharField(source='client.telephone', read_only=True)
    client_code = serializers.SerializerMethodField()

    def get_client_code(self, obj):
        if obj.client:
            return str(obj.client.uuid) if obj.client.uuid else str(obj.client.id)
        return None
    # Coordonnées GPS du client
    client_lat = serializers.DecimalField(source='client.lat', max_digits=10, decimal_places=7, read_only=True, allow_null=True)
    client_lng = serializers.DecimalField(source='client.lng', max_digits=10, decimal_places=7, read_only=True, allow_null=True)

    class Meta:
        model = ArretTourneeMobile
        fields = [
            'id', 'tournee', 'client', 'client_nom', 'client_prenom', 'client_code',
            'client_adresse', 'client_telephone',
            'client_lat', 'client_lng',
            'ordre_passage', 'statut',
            'heure_prevue', 'heure_arrivee', 'heure_depart',
            'latitude', 'longitude',
            'signature_base64', 'photo_livraison', 'nom_receptionnaire',
            'motif_echec', 'notes_echec', 'notes',
            'created_at', 'updated_at'
        ]
        read_only_fields = ['created_at', 'updated_at']


class ArretTourneeSyncSerializer(serializers.ModelSerializer):
    """Serializer simplifié pour synchronisation mobile"""
    # Informations du client pour affichage
    client_nom = serializers.CharField(source='client.nom', read_only=True)
    client_adresse = serializers.CharField(source='client.adresse', read_only=True)
    client_telephone = serializers.CharField(source='client.telephone', read_only=True)
    # Coordonnées GPS du client (pour navigation)
    client_lat = serializers.DecimalField(source='client.lat', max_digits=10, decimal_places=7, read_only=True, allow_null=True)
    client_lng = serializers.DecimalField(source='client.lng', max_digits=10, decimal_places=7, read_only=True, allow_null=True)

    class Meta:
        model = ArretTourneeMobile
        fields = [
            'id', 'client', 'client_nom', 'client_adresse', 'client_telephone',
            'client_lat', 'client_lng',
            'ordre_passage', 'statut',
            'heure_prevue', 'heure_arrivee', 'heure_depart',
            'latitude', 'longitude',
            'signature_base64', 'nom_receptionnaire',
            'motif_echec', 'notes_echec', 'notes'
        ]


class LigneVenteTourneeSerializer(serializers.ModelSerializer):
    """Serializer pour LigneVenteTournee"""
    produit_reference = serializers.CharField(source='produit.reference', read_only=True)
    produit_designation = serializers.CharField(source='produit.designation', read_only=True)
    # Unités par carton du produit (1 = pas de conditionnement carton)
    produit_unites_par_carton = serializers.SerializerMethodField()

    class Meta:
        model = LigneVenteTourneeMobile
        fields = [
            'id', 'vente', 'produit', 'produit_reference', 'produit_designation',
            'produit_unites_par_carton',
            'quantite', 'prix_unitaire', 'taux_tva',
            'montant_ht', 'montant_tva', 'montant_ttc',
            'created_at'
        ]
        read_only_fields = ['montant_ht', 'montant_tva', 'montant_ttc', 'created_at']

    def get_produit_unites_par_carton(self, obj):
        return obj.produit.get_unites_par_carton() if obj.produit_id else 1


class VenteTourneeSerializer(serializers.ModelSerializer):
    """Serializer pour VenteTournee"""
    lignes = LigneVenteTourneeSerializer(many=True, read_only=True)
    client_nom = serializers.CharField(source='client.nom', read_only=True)
    # Pour l'app mobile : mode de paiement et reste à payer (sinon, après synchro, une vente
    # à crédit redevenait « espèces / reste 0 » sur le téléphone)
    mode_paiement = serializers.CharField(source='type_paiement', read_only=True)
    reste_a_payer = serializers.SerializerMethodField()

    def get_reste_a_payer(self, obj):
        from decimal import Decimal
        # montant_paye inclut la monnaie rendue : l'argent réellement gardé est payé - rendu
        recu = (obj.montant_paye or Decimal('0')) - (obj.montant_rendu or Decimal('0'))
        return float(max(Decimal('0'), (obj.montant_total or Decimal('0')) - recu))

    class Meta:
        model = VenteTourneeMobile
        fields = [
            'id', 'tournee', 'arret', 'client', 'client_nom',
            'numero_vente', 'date_vente',
            'montant_ht', 'montant_tva', 'montant_total',
            'type_paiement', 'montant_paye', 'montant_rendu',
            'est_synchronise', 'date_synchronisation',
            'notes', 'lignes', 'app_id', 'mode_paiement', 'reste_a_payer',
            'created_at', 'updated_at'
        ]
        read_only_fields = ['created_at', 'updated_at', 'est_synchronise', 'date_synchronisation', 'app_id']


class VenteTourneeCreateSerializer(serializers.ModelSerializer):
    """Serializer pour création de vente depuis mobile"""
    lignes = LigneVenteTourneeSerializer(many=True)

    class Meta:
        model = VenteTourneeMobile
        fields = [
            'tournee', 'arret', 'client',
            'numero_vente', 'date_vente',
            'montant_ht', 'montant_tva', 'montant_total',
            'type_paiement', 'montant_paye', 'montant_rendu',
            'notes', 'lignes'
        ]

    def create(self, validated_data):
        from API.models import ProductStock

        lignes_data = validated_data.pop('lignes')
        vente = VenteTourneeMobile.objects.create(**validated_data)

        # Récupérer le van du livreur pour décrémenter le stock
        livreur = None
        if vente.tournee and vente.tournee.livreur:
            livreur = vente.tournee.livreur

        for ligne_data in lignes_data:
            ligne = LigneVenteTourneeMobile.objects.create(vente=vente, **ligne_data)

            # Décrémenter le stock du van si le livreur a un entrepôt
            if livreur and livreur.entrepot and ligne.produit:
                try:
                    stock = ProductStock.objects.get(
                        warehouse=livreur.entrepot,
                        produit=ligne.produit
                    )
                    stock.quantity = max(0, stock.quantity - ligne.quantite)
                    stock.save()
                except ProductStock.DoesNotExist:
                    pass  # Pas de stock pour ce produit dans ce van

        # Marquer comme synchronisé
        vente.est_synchronise = True
        vente.date_synchronisation = timezone.now()
        vente.save()

        return vente


class LigneVenteMobileSerializer(serializers.Serializer):
    """Serializer pour les lignes de vente depuis l'app mobile"""
    # Accepter string ou int pour produit (le mobile peut envoyer une string)
    produit = serializers.CharField(max_length=50)
    quantite = serializers.DecimalField(max_digits=10, decimal_places=2)
    prix_unitaire = serializers.DecimalField(max_digits=10, decimal_places=2)
    total = serializers.DecimalField(max_digits=10, decimal_places=2, required=False)
    montant = serializers.DecimalField(max_digits=10, decimal_places=2, required=False)  # Alias pour total


class VenteMobileCreateSerializer(serializers.Serializer):
    """Serializer pour création de vente depuis l'app mobile (format simplifié)"""
    app_id = serializers.CharField(max_length=200, required=False)
    # Accepter string ou int pour client (le mobile peut envoyer une string)
    client = serializers.CharField(max_length=50)
    # ID du livreur pour décrémenter le stock du van (envoyé par l'app mobile)
    livreur = serializers.IntegerField(required=False, allow_null=True)
    # Tournée de la vente, envoyée par l'app mobile (prioritaire sur la recherche automatique)
    tournee = serializers.IntegerField(required=False, allow_null=True)
    # Modes de paiement acceptés : espèces, chèque ou crédit (carte et virement retirés)
    mode_paiement = serializers.ChoiceField(choices=['especes', 'credit', 'cheque'])
    montant_total = serializers.DecimalField(max_digits=10, decimal_places=2)
    montant_paye = serializers.DecimalField(max_digits=10, decimal_places=2, required=False, default=0)
    montant_rendu = serializers.DecimalField(max_digits=10, decimal_places=2, required=False, default=0)
    reste_a_payer = serializers.DecimalField(max_digits=10, decimal_places=2, required=False, default=0)
    # Date/heure réelle de la vente sur le téléphone (sinon : heure de la synchronisation,
    # qui peut tomber le lendemain et fausser la caisse du jour)
    date_vente = serializers.DateTimeField(required=False, allow_null=True)
    lignes_vente = LigneVenteMobileSerializer(many=True)

    def create(self, validated_data):
        """Atomique (vente + lignes + sorties de stock du van) et idempotente sur app_id,
        y compris quand deux envois de la même vente arrivent en même temps."""
        from django.db import IntegrityError, transaction
        app_id = validated_data.get('app_id')
        try:
            with transaction.atomic():
                return self._create(validated_data)
        except IntegrityError:
            existing = VenteTourneeMobile.objects.filter(app_id=app_id).first() if app_id else None
            if existing:
                return existing
            raise

    def _create(self, validated_data):
        import logging
        import uuid
        from datetime import timedelta
        from decimal import Decimal
        from API.models import ProductStock, Client as ClientModel
        from .distribution_models import LivreurDistribution, TourneeMobile, ClientLivreurHebdo

        logger = logging.getLogger(__name__)

        lignes_data = validated_data.pop('lignes_vente')
        client_id_str = validated_data.pop('client')
        livreur_id_from_mobile = validated_data.pop('livreur', None)  # ID du livreur envoyé par l'app mobile
        tournee_id_from_mobile = validated_data.pop('tournee', None)  # tournée choisie sur le téléphone
        mode_paiement = validated_data.pop('mode_paiement')
        montant_total = validated_data.pop('montant_total')
        montant_paye = validated_data.pop('montant_paye', 0)
        montant_rendu = validated_data.pop('montant_rendu', 0)
        reste_a_payer = validated_data.pop('reste_a_payer', 0)
        app_id = validated_data.pop('app_id', None)
        date_vente = validated_data.pop('date_vente', None) or timezone.now()
        if date_vente > timezone.now() + timedelta(minutes=10):
            date_vente = timezone.now()  # horloge du téléphone en avance : on ne date pas dans le futur

        # Convertir client_id en int (le mobile peut envoyer une string)
        try:
            client_id = int(str(client_id_str).strip())
        except (ValueError, TypeError):
            raise serializers.ValidationError({'client': f'ID client invalide: {client_id_str}'})

        # Vérifier si une vente avec cet app_id existe déjà (déduplication)
        # (avant : recherche de l'app_id complet dans numero_vente, qui n'en contient que
        # les 8 derniers caractères → jamais trouvé → vente et stock dupliqués à chaque renvoi)
        if app_id:
            existing_vente = VenteTourneeMobile.objects.filter(app_id=app_id).first()
            if existing_vente:
                logger.info(f"Vente déjà synchronisée avec app_id={app_id}, retour de la vente existante")
                return existing_vente

        # Récupérer le client
        try:
            client = ClientModel.objects.get(id=client_id)
        except ClientModel.DoesNotExist:
            raise serializers.ValidationError({'client': f'Client introuvable avec ID: {client_id}'})

        # PRIORITÉ 1: Utiliser le livreur_id envoyé par l'app mobile (le plus fiable)
        livreur = None
        if livreur_id_from_mobile:
            try:
                livreur = LivreurDistribution.objects.get(id=livreur_id_from_mobile)
                logger.info(f"Livreur trouvé via ID mobile: {livreur.nom} (ID: {livreur_id_from_mobile})")
            except LivreurDistribution.DoesNotExist:
                logger.warning(f"Livreur avec ID {livreur_id_from_mobile} introuvable, recherche alternative...")

        # Sinon : le livreur du compte qui envoie la vente (son téléphone). JAMAIS un livreur
        # deviné à partir du client (avant : clients assignés, planning, tournées du jour) : la
        # vente partait sur le compte et le stock du van d'un AUTRE vendeur.
        if not livreur:
            livreur = _livreur_du_compte(self.context.get('request'))
            if livreur:
                logger.info(f"Livreur du compte connecté: {livreur.nom}")

        if not livreur:
            logger.warning(f"Aucun livreur trouvé pour le client {client.id} ({client.nom}). Le stock ne sera pas décrémenté.")
        else:
            logger.info(f"✅ Livreur trouvé: {livreur.nom} (ID: {livreur.id}), entrepot: {livreur.entrepot.name if livreur.entrepot else 'AUCUN'}")

        # Mapper mode_paiement vers type_paiement
        type_paiement_map = {
            'especes': 'especes',
            'credit': 'credit',
            'cheque': 'cheque',
            'virement': 'virement'
        }

        # Générer un numéro de vente unique (inclure app_id pour traçabilité)
        numero_vente = f"VM-{timezone.now().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6].upper()}"
        if app_id:
            numero_vente = f"{numero_vente}-{app_id[-8:]}"  # Ajouter les 8 derniers caractères de app_id

        # Trouver la tournée active du livreur pour lier la vente
        tournee = None
        arret = None
        today = timezone.now().date()

        # PRIORITÉ : la tournée envoyée par le téléphone (si elle existe et appartient au livreur)
        if tournee_id_from_mobile:
            tournee = TourneeMobile.objects.filter(id=tournee_id_from_mobile).select_related('livreur').first()
            if tournee and livreur and tournee.livreur_id and tournee.livreur_id != livreur.id:
                logger.warning(f"Tournée {tournee_id_from_mobile} n'appartient pas au livreur {livreur.id}, ignorée")
                tournee = None
            if tournee:
                if not livreur and tournee.livreur:
                    livreur = tournee.livreur  # le stock du van sera bien décrémenté
                arret = ArretTourneeMobile.objects.filter(tournee=tournee, client=client).first()

        if livreur and not tournee:
            # Chercher une tournée active ou en cours pour ce livreur
            tournee = TourneeMobile.objects.filter(
                livreur=livreur,
                date_tournee=today,
                statut__in=['en_cours', 'planifiee']
            ).first()

            # Si pas de tournée aujourd'hui, chercher la tournée la plus récente
            if not tournee:
                tournee = TourneeMobile.objects.filter(
                    livreur=livreur,
                    statut__in=['en_cours', 'planifiee', 'terminee']
                ).order_by('-date_tournee').first()

            if tournee:
                logger.info(f"Tournée trouvée pour la vente: {tournee.id} ({tournee.date_tournee})")
                # Chercher l'arrêt correspondant au client dans cette tournée
                arret = ArretTourneeMobile.objects.filter(
                    tournee=tournee,
                    client=client
                ).first()
                if arret:
                    logger.info(f"Arrêt trouvé: {arret.id}")
            else:
                logger.warning(f"Aucune tournée trouvée pour le livreur {livreur.id}")

        # Créer la vente
        vente = VenteTourneeMobile.objects.create(
            client=client,
            tournee=tournee,  # Lier à la tournée
            arret=arret,      # Lier à l'arrêt
            numero_vente=numero_vente,
            app_id=app_id or None,
            montant_total=montant_total,
            montant_paye=montant_paye,
            montant_rendu=montant_rendu,
            type_paiement=type_paiement_map.get(mode_paiement, 'especes'),
            date_vente=date_vente,
            est_synchronise=True,
            date_synchronisation=timezone.now()
        )

        # Créer les lignes et décrémenter le stock
        logger.info(f"Création de {len(lignes_data)} lignes pour vente {vente.numero_vente}")
        lignes_creees = 0

        for idx, ligne_data in enumerate(lignes_data):
            produit_id_raw = ligne_data.get('produit')
            quantite = ligne_data.get('quantite', 0)
            prix_unitaire = ligne_data.get('prix_unitaire', 0)

            logger.info(f"Ligne {idx}: produit_id_raw={produit_id_raw} (type={type(produit_id_raw).__name__}), quantite={quantite}, prix={prix_unitaire}")

            # Convertir produit_id en int (le mobile peut envoyer une string)
            try:
                produit_id = int(str(produit_id_raw).strip())
            except (ValueError, TypeError) as e:
                logger.error(f"ID produit invalide: {produit_id_raw}, erreur: {e}, ligne ignorée")
                continue

            try:
                produit = Produit.objects.get(id=produit_id)
                logger.info(f"Produit trouvé: {produit.id} - {produit.designation}")
            except Produit.DoesNotExist:
                logger.error(f"Produit introuvable avec ID: {produit_id}, ligne ignorée")
                continue

            # Si prix_unitaire n'est pas fourni ou est 0, utiliser le prix de PrixProduit
            if not prix_unitaire or prix_unitaire == 0:
                # Prix du type de client (même calcul que le catalogue : prix_par_type)
                from .distribution_prix_stock import prix_unitaire_client
                prix_unitaire = prix_unitaire_client(produit, client)
                logger.info(f"Prix du type de client: {prix_unitaire} pour {produit.designation}")

            # Créer la ligne de vente. Le prix envoyé par le téléphone est le prix payé (TTC) :
            # taux_tva=0, sinon le modèle ajoutait 20 % de TVA (lignes à 120 % du total).
            # Une erreur ici fait échouer TOUTE la vente (transaction annulée, le téléphone
            # renverra) au lieu de perdre la ligne en silence alors que le stock était déduit.
            prix_unitaire = Decimal(str(prix_unitaire or 0))
            ligne = LigneVenteTourneeMobile.objects.create(
                vente=vente,
                produit=produit,
                quantite=quantite,
                prix_unitaire=prix_unitaire,
                taux_tva=Decimal('0'),
            )
            lignes_creees += 1
            logger.info(f"Ligne créée: {ligne.id} - {produit.designation} x {quantite}")

            # Décrémenter le stock du van du livreur
            if livreur and livreur.entrepot:
                try:
                    # Récupérer ou créer le stock dans le van
                    stock, created = ProductStock.objects.get_or_create(
                        warehouse=livreur.entrepot,
                        produit=produit,
                        defaults={'quantity': 0}
                    )
                    if created:
                        logger.info(f"Stock créé pour {produit.designation} dans {livreur.entrepot.name}")

                    # Décrémenter le stock
                    old_qty = stock.quantity
                    stock.quantity = max(0, stock.quantity - quantite)
                    stock.save()
                    logger.info(f"✅ Stock décrémenté: {produit.designation} {old_qty} -> {stock.quantity} (-{quantite}) dans {livreur.entrepot.name}")
                except Exception as e:
                    logger.error(f"❌ Erreur décrémentation stock: {e}")
            elif livreur and not livreur.entrepot:
                logger.warning(f"⚠️ Livreur {livreur.nom} n'a pas d'entrepôt (van) assigné - stock non décrémenté pour produit {produit.id}")
            elif not livreur:
                logger.warning(f"⚠️ Pas de livreur - stock non décrémenté pour produit {produit.id}")

        # Si reste à payer > 0, enregistrer l'info
        if reste_a_payer > 0:
            logger.info(f"Vente avec paiement partiel pour client {client.id} ({client.nom}): reste à payer = {reste_a_payer} DZD")
            # TODO: Ajouter le champ solde_actuel au modèle Client si besoin de suivre les dettes

        logger.info(f"Vente {vente.numero_vente} créée avec {lignes_creees}/{len(lignes_data)} lignes")

        return vente


class TourneeSerializer(serializers.ModelSerializer):
    """Serializer pour Tournee"""
    livreur_nom = serializers.CharField(source='livreur.nom', read_only=True)
    livreur_matricule = serializers.CharField(source='livreur.matricule', read_only=True)
    code_prix_libelle = serializers.CharField(source='code_prix.libelle', read_only=True, allow_null=True)
    code_prix_code = serializers.CharField(source='code_prix.code', read_only=True, allow_null=True)
    # Entrepôt de départ : le formulaire web envoie `warehouse`
    warehouse = serializers.PrimaryKeyRelatedField(
        source='entrepot_depart', queryset=Warehouse.objects.all(),
        required=False, allow_null=True
    )
    warehouse_nom = serializers.CharField(source='entrepot_depart.name', read_only=True, allow_null=True)
    warehouse_code = serializers.CharField(source='entrepot_depart.code', read_only=True, allow_null=True)
    arrets = ArretTourneeSerializer(many=True, read_only=True)
    statistiques = serializers.SerializerMethodField()

    # Statuts pour lesquels le choix de l'entrepôt est reporté sur la fiche du livreur
    STATUTS_SYNC_ENTREPOT = ('planifiee', 'en_cours')

    class Meta:
        model = TourneeMobile
        fields = [
            'id', 'livreur', 'livreur_nom', 'livreur_matricule',
            'warehouse', 'warehouse_nom', 'warehouse_code',
            'date_tournee', 'numero_tournee', 'statut',
            'code_prix', 'code_prix_libelle', 'code_prix_code',
            'heure_debut', 'heure_fin',
            'position_depart_lat', 'position_depart_lng',
            'position_fin_lat', 'position_fin_lng',
            'distance_km', 'argent_depart',
            'est_cloturee', 'date_cloture', 'cloturee_par',
            'notes', 'arrets', 'statistiques',
            'created_at', 'updated_at'
        ]
        read_only_fields = ['created_at', 'updated_at', 'est_cloturee', 'date_cloture']

    def _sync_entrepot_livreur(self, tournee):
        """Reporte l'entrepôt de départ de la tournée sur la fiche du livreur.

        Uniquement pour les tournées planifiées ou en cours : modifier une tournée
        terminée / clôturée ne doit pas changer le van actuel du livreur.
        """
        livreur = tournee.livreur
        entrepot = tournee.entrepot_depart
        if not livreur or not entrepot:
            return
        if tournee.statut not in self.STATUTS_SYNC_ENTREPOT:
            return
        if livreur.entrepot_id != entrepot.id:
            livreur.entrepot = entrepot
            livreur.save(update_fields=['entrepot', 'updated_at'])

    def create(self, validated_data):
        # Aucun entrepôt choisi : reprendre celui de la fiche du livreur
        if not validated_data.get('entrepot_depart'):
            livreur = validated_data.get('livreur')
            if livreur and livreur.entrepot_id:
                validated_data['entrepot_depart'] = livreur.entrepot
        tournee = super().create(validated_data)
        self._sync_entrepot_livreur(tournee)
        return tournee

    def update(self, instance, validated_data):
        # Un entrepôt vide envoyé par le formulaire ne doit pas effacer celui déjà enregistré
        if 'entrepot_depart' in validated_data and validated_data['entrepot_depart'] is None:
            validated_data.pop('entrepot_depart')
        entrepot_envoye = 'entrepot_depart' in validated_data
        tournee = super().update(instance, validated_data)
        if entrepot_envoye:
            self._sync_entrepot_livreur(tournee)
        return tournee

    def get_statistiques(self, obj):
        import json
        import logging
        logger = logging.getLogger(__name__)

        try:
            stats = obj.stats()
        except Exception as e:
            logger.error(f"[TourneeSerializer] stats() failed for tournee {obj.id}: {e}")
            stats = {
                'total_arrets': 0, 'arrets_livres': 0, 'arrets_echec': 0,
                'arrets_en_attente': 0, 'taux_reussite': 0, 'ca_total': 0,
                'error': str(e),
            }

        # Détail des arrêts (utilise le prefetch_related si disponible)
        arrets_visites = []
        arrets_restants = []
        try:
            for arret in obj.arrets.all():
                arret_data = {
                    'id': arret.id,
                    'client_nom': arret.client.nom if arret.client else 'Client inconnu',
                    'client_prenom': arret.client.prenom if arret.client else '',
                    'adresse': arret.client.adresse if arret.client else '',
                    'client_lat': float(arret.client.lat) if arret.client and arret.client.lat else None,
                    'client_lng': float(arret.client.lng) if arret.client and arret.client.lng else None,
                    'latitude': float(arret.latitude) if arret.latitude else None,
                    'longitude': float(arret.longitude) if arret.longitude else None,
                    'ordre': arret.ordre_passage,
                    'heure_prevue': str(arret.heure_prevue) if arret.heure_prevue else None,
                    'statut': arret.statut,
                    'heure_arrivee': str(arret.heure_arrivee) if arret.heure_arrivee else None,
                    'nom_receptionnaire': arret.nom_receptionnaire or '',
                    'motif_echec': arret.motif_echec or '',
                }
                if arret.statut in ['livre', 'echec']:
                    arrets_visites.append(arret_data)
                else:
                    arrets_restants.append(arret_data)
        except Exception as e:
            logger.error(f"[TourneeSerializer] arrets loop failed for tournee {obj.id}: {e}")

        stats['arrets_visites'] = arrets_visites
        stats['arrets_restants'] = arrets_restants

        # Informations caisse
        try:
            rapport_caisse = obj.rapport_caisse
            detail_billets = {}
            if hasattr(rapport_caisse, 'detail_billets') and rapport_caisse.detail_billets:
                detail_billets = rapport_caisse.detail_billets if isinstance(rapport_caisse.detail_billets, dict) else {}
            stats['caisse'] = {
                'fonds_depart': float(rapport_caisse.fonds_depart or 0),
                'total_especes': float(rapport_caisse.total_especes or 0),
                'total_cartes': float(rapport_caisse.total_cartes or 0),
                'total_cheques': float(rapport_caisse.total_cheques or 0),
                'total_credits': float(rapport_caisse.total_credits or 0),
                'total_encaissements': float(rapport_caisse.total_encaissements or 0),
                'total_depenses': float(rapport_caisse.total_depenses or 0),
                'solde_final_theorique': float(rapport_caisse.solde_final_theorique or 0),
                'solde_final_reel': float(rapport_caisse.solde_final_reel or 0),
                'ecart': float(rapport_caisse.ecart or 0),
                'detail_billets': detail_billets,
                'statut': rapport_caisse.statut,
            }
        except RapportCaisseMobile.DoesNotExist:
            stats['caisse'] = None
        except Exception as e:
            logger.error(f"[TourneeSerializer] rapport_caisse failed for tournee {obj.id}: {e}")
            stats['caisse'] = None

        # Convertir les Decimal en float pour la sérialisation JSON
        if 'ca_total' in stats and hasattr(stats['ca_total'], '__float__'):
            stats['ca_total'] = float(stats['ca_total'])

        return stats


class TourneeSyncSerializer(serializers.ModelSerializer):
    """Serializer simplifié pour synchronisation mobile"""
    arrets = ArretTourneeSyncSerializer(many=True, read_only=True)

    class Meta:
        model = TourneeMobile
        fields = [
            'id', 'date_tournee', 'numero_tournee', 'statut',
            'heure_debut', 'heure_fin',
            'position_depart_lat', 'position_depart_lng',
            'distance_km', 'argent_depart', 'arrets'
        ]


class DepenseTourneeSerializer(serializers.ModelSerializer):
    """Serializer pour DepenseTournee"""
    class Meta:
        model = DepenseTourneeMobile
        fields = [
            'id', 'rapport_caisse', 'type_depense', 'montant',
            'description', 'photo_recu', 'date_depense',
            'created_at'
        ]
        read_only_fields = ['created_at']


class RapportCaisseSerializer(serializers.ModelSerializer):
    """Serializer pour RapportCaisse"""
    depenses = DepenseTourneeSerializer(many=True, read_only=True)
    tournee_numero = serializers.CharField(source='tournee.numero_tournee', read_only=True)
    livreur_nom = serializers.CharField(source='tournee.livreur.nom', read_only=True)

    class Meta:
        model = RapportCaisseMobile
        fields = [
            'id', 'tournee', 'tournee_numero', 'livreur_nom',
            'fonds_depart',
            'total_especes', 'total_cartes', 'total_cheques', 'total_credits',
            'total_encaissements',
            'carburant', 'reparations', 'autres_depenses', 'total_depenses',
            'solde_final_theorique', 'solde_final_reel', 'ecart',
            'justification_ecart',
            'statut', 'valide_par', 'date_validation',
            'a_des_anomalies', 'notes_anomalies',
            'depenses',
            'created_at', 'updated_at'
        ]
        read_only_fields = [
            'total_encaissements', 'total_depenses',
            'solde_final_theorique', 'ecart', 'a_des_anomalies',
            'created_at', 'updated_at'
        ]


class SyncLogSerializer(serializers.ModelSerializer):
    """Serializer pour SyncLog"""
    livreur_nom = serializers.CharField(source='livreur.nom', read_only=True)

    class Meta:
        model = SyncLogMobile
        fields = [
            'id', 'livreur', 'livreur_nom',
            'type_sync', 'statut',
            'nb_tournees', 'nb_ventes', 'nb_arrets',
            'message', 'erreur_details',
            'date_sync', 'duree_secondes',
            'device_id', 'app_version'
        ]
        read_only_fields = ['date_sync']


# Serializers pour synchronisation complète


class SyncDeltaSerializer(serializers.Serializer):
    """Serializer pour les deltas de synchronisation (changements depuis dernière sync)"""
    derniere_sync = serializers.DateTimeField(required=False, allow_null=True)
    livreur_id = serializers.IntegerField(required=True)
    device_id = serializers.CharField(max_length=100, required=False)
    app_version = serializers.CharField(max_length=20, required=False)


class SyncResponseSerializer(serializers.Serializer):
    """Serializer pour la réponse de synchronisation"""
    timestamp = serializers.DateTimeField()
    tournees = TourneeSyncSerializer(many=True)
    nb_tournees = serializers.IntegerField()
    nb_arrets = serializers.IntegerField()
    message = serializers.CharField()


class MobileSyncPushSerializer(serializers.Serializer):
    """Serializer pour push de données depuis mobile vers serveur"""
    livreur_id = serializers.IntegerField()
    device_id = serializers.CharField(max_length=100, required=False)
    app_version = serializers.CharField(max_length=20, required=False)

    # Données à synchroniser
    ventes = VenteTourneeCreateSerializer(many=True, required=False)
    arrets_updates = ArretTourneeSyncSerializer(many=True, required=False)
    tournee_updates = serializers.DictField(required=False)
    depenses = DepenseTourneeSerializer(many=True, required=False)


# ========================================
# Serializers pour Commandes Clients
# ========================================

class LigneCommandeClientSerializer(serializers.ModelSerializer):
    """Serializer pour LigneCommandeClient (lecture)"""
    produit_reference = serializers.CharField(source='produit.reference', read_only=True)
    produit_designation = serializers.CharField(source='produit.designation', read_only=True)
    produit_image = serializers.ImageField(source='produit.image', read_only=True)
    # Unités par carton du produit (1 = pas de conditionnement carton)
    produit_unites_par_carton = serializers.SerializerMethodField()

    class Meta:
        model = LigneCommandeClient
        fields = [
            'id', 'produit', 'produit_reference', 'produit_designation', 'produit_image',
            'produit_unites_par_carton',
            'quantite', 'quantite_commandee', 'quantite_avant_livraison', 'quantite_livree',
            'prix_unitaire_ht', 'taux_tva',
            'montant_ht', 'montant_tva', 'montant_ttc',
            'created_at', 'updated_at'
        ]
        read_only_fields = ['montant_ht', 'montant_tva', 'montant_ttc', 'created_at', 'updated_at',
                            'quantite_commandee', 'quantite_avant_livraison', 'quantite_livree']

    def get_produit_unites_par_carton(self, obj):
        return obj.produit.get_unites_par_carton() if obj.produit_id else 1


class LigneCommandeClientCreateSerializer(serializers.Serializer):
    """Serializer pour créer des lignes de commande depuis l'application mobile"""
    produit = serializers.PrimaryKeyRelatedField(queryset=Produit.objects.all())
    quantite = serializers.DecimalField(max_digits=10, decimal_places=2)
    # Facultatif : absent ou 0 à la création → prix du type de client (CommandeClientCreateSerializer)
    prix_unitaire_ht = serializers.DecimalField(max_digits=10, decimal_places=2, required=False, allow_null=True)
    taux_tva = serializers.DecimalField(max_digits=5, decimal_places=2, required=False, default=0)

    def to_internal_value(self, data):
        # L'application mobile envoie `prix_unitaire` (et non `prix_unitaire_ht`) lors d'une
        # livraison. En mise à jour partielle le champ n'est pas obligatoire : il était donc
        # ignoré, la ligne recréée avec un prix NULL et le calcul des montants plantait (500).
        if hasattr(data, 'get') and data.get('prix_unitaire_ht') in (None, '') \
                and data.get('prix_unitaire') not in (None, ''):
            data = dict(data.items())
            data['prix_unitaire_ht'] = data['prix_unitaire']
        return super().to_internal_value(data)


class CommandeClientSerializer(serializers.ModelSerializer):
    passee_par_nom = serializers.CharField(source='passee_par.nom', read_only=True, allow_null=True, default=None)
    """Serializer pour lire les commandes clients"""
    lignes = LigneCommandeClientSerializer(many=True, read_only=True)
    client_nom = serializers.CharField(source='client.nom', read_only=True)
    client_prenom = serializers.CharField(source='client.prenom', read_only=True)
    client_telephone = serializers.CharField(source='client.telephone', read_only=True, allow_null=True)
    client_adresse = serializers.CharField(source='client.adresse', read_only=True, allow_null=True)
    # Coordonnées GPS du client (pour navigation)
    client_lat = serializers.DecimalField(source='client.lat', max_digits=10, decimal_places=7, read_only=True, allow_null=True)
    client_lng = serializers.DecimalField(source='client.lng', max_digits=10, decimal_places=7, read_only=True, allow_null=True)
    livreur_nom = serializers.SerializerMethodField()
    # Informations supplémentaires du livreur et du van
    livreur_matricule = serializers.SerializerMethodField()
    vehicule_immatriculation = serializers.SerializerMethodField()
    entrepot_nom = serializers.SerializerMethodField()

    class Meta:
        model = CommandeClient
        fields = [
            'id', 'reference', 'company',
            'client', 'client_nom', 'client_prenom',
            'client_telephone', 'client_adresse',
            'client_lat', 'client_lng',
            'livreur', 'livreur_nom', 'livreur_matricule', 'tournee', 'tournee_livraison',
            'passee_par', 'passee_par_nom',
            'vehicule_immatriculation', 'entrepot_nom',
            'statut', 'date_commande', 'date_livraison_souhaitee', 'date_livraison_reelle',
            'montant_total_ht', 'montant_total_ttc',
            # Champs de paiement
            'est_paye', 'type_paiement', 'montant_paye', 'date_paiement',
            'notes', 'notes_preparation',
            'lignes', 'lignes_retirees', 'app_id', 'synced_at',
            'created_at', 'updated_at'
        ]
        read_only_fields = ['reference', 'created_at', 'updated_at', 'synced_at']

    lignes_retirees = serializers.SerializerMethodField()

    def get_lignes_retirees(self, obj):
        """Produits retirés après la commande, avec leurs unités par carton."""
        retirees = list(obj.lignes_retirees or [])
        if not retirees:
            return []
        produits = {p.id: p for p in Produit.objects.filter(id__in=[r.get('produit') for r in retirees])}
        for r in retirees:
            p = produits.get(r.get('produit'))
            r['produit_unites_par_carton'] = p.get_unites_par_carton() if p else 1
        return retirees

    def get_livreur_nom(self, obj):
        """Retourne le nom du livreur"""
        if obj.livreur:
            return obj.livreur.nom
        return None

    def get_livreur_matricule(self, obj):
        """Retourne le matricule du livreur"""
        if obj.livreur:
            return obj.livreur.matricule
        return None

    def get_vehicule_immatriculation(self, obj):
        """Retourne l'immatriculation du véhicule du livreur"""
        if obj.livreur:
            return obj.livreur.vehicule_immatriculation
        return None

    def get_entrepot_nom(self, obj):
        """Retourne le nom du van/entrepôt du livreur"""
        if obj.livreur and obj.livreur.entrepot:
            return obj.livreur.entrepot.name
        return None


class CommandeClientCreateSerializer(serializers.ModelSerializer):
    """Serializer pour créer des commandes depuis l'application mobile"""
    lignes = LigneCommandeClientCreateSerializer(many=True)
    company = serializers.PrimaryKeyRelatedField(
        queryset=Company.objects.all(),
        required=False,
        allow_null=True
    )
    client = serializers.PrimaryKeyRelatedField(
        queryset=Client.objects.all(),
        required=False,
        allow_null=True
    )
    # Champs pour gérer les clients créés localement dans l'app mobile
    app_client_id = serializers.CharField(required=False, allow_null=True, allow_blank=True)
    client_nom = serializers.CharField(required=False, allow_null=True, allow_blank=True)

    livreur = serializers.PrimaryKeyRelatedField(
        queryset=LivreurDistribution.objects.all(),
        required=False,
        allow_null=True
    )
    # Tournée envoyée par le téléphone (id) : une tournée inconnue est ignorée, pas refusée,
    # pour ne jamais bloquer l'envoi d'une commande
    tournee = serializers.IntegerField(source='tournee_id', required=False, allow_null=True)
    # Champs de paiement
    est_paye = serializers.BooleanField(required=False, default=False)
    # Espèces, chèque ou crédit (ou non payé) : carte et virement ne sont plus proposés.
    # Une ANCIENNE commande en carte/virement garde son type quand on la modifie (sinon le
    # formulaire du PC, qui renvoie le type, ne pourrait plus la modifier du tout).
    type_paiement = serializers.CharField(required=False, default='non_paye', allow_blank=True)

    def validate_type_paiement(self, value):
        value = (value or '').strip() or 'non_paye'
        if value == 'espece':
            value = 'especes'
        if value in ('especes', 'cheque', 'credit', 'non_paye'):
            return value
        if self.instance is not None and getattr(self.instance, 'type_paiement', None) == value:
            return value  # ancien type conservé tel quel
        raise serializers.ValidationError(f'Type de paiement invalide : {value} (espèces, chèque ou crédit)')
    montant_paye = serializers.DecimalField(
        max_digits=12,
        decimal_places=2,
        required=False,
        default=0
    )
    date_paiement = serializers.DateTimeField(required=False, allow_null=True)

    class Meta:
        model = CommandeClient
        fields = [
            'company', 'client', 'app_client_id', 'client_nom', 'livreur', 'tournee',
            'date_livraison_souhaitee', 'notes', 'app_id', 'lignes',
            # Champs de paiement
            'est_paye', 'type_paiement', 'montant_paye', 'date_paiement'
        ]

    @staticmethod
    def _client_par_nom_complet(client_nom, livreur=None):
        """Client dont « prénom nom » (ou « nom prénom ») vaut exactement client_nom.

        Plusieurs homonymes : on garde celui assigné au livreur s'il est unique,
        sinon on refuse (400) plutôt que de deviner.
        """
        from django.db.models import Value
        from django.db.models.functions import Concat, Lower, Trim

        cible = ' '.join(str(client_nom).split()).lower()
        if not cible:
            return None
        candidats = list(
            Client.objects
            .annotate(
                pn=Lower(Trim(Concat('prenom', Value(' '), 'nom'))),
                np=Lower(Trim(Concat('nom', Value(' '), 'prenom'))),
            )
            .filter(models.Q(pn=cible) | models.Q(np=cible) | models.Q(prenom='', nom__iexact=cible))
        )
        if len(candidats) <= 1:
            return candidats[0] if candidats else None
        if livreur is not None:
            assignes = [c for c in candidats if livreur.clients_assignes.filter(pk=c.pk).exists()]
            if len(assignes) == 1:
                return assignes[0]
        raise serializers.ValidationError({
            'client': f'Plusieurs clients s\'appellent « {client_nom} ». '
                      f'Synchronisez le client depuis le téléphone ou choisissez-le sur le web.'
        })

    def create(self, validated_data):
        """Création d'une commande avec ses lignes et son acompte, EN UN SEUL BLOC.

        Avant : la commande était enregistrée, puis ses lignes une à une, hors transaction. Une
        erreur entre les deux laissait une commande vide ou incomplète ; au renvoi suivant, le
        serveur répondait « déjà reçue » (même app_id) et le téléphone la croyait envoyée.
        Désormais, en cas d'erreur, rien n'est enregistré et le téléphone la renvoie en entier.
        """
        from django.db import transaction
        with transaction.atomic():
            return self._create(validated_data)

    def _create(self, validated_data):
        import logging
        logger = logging.getLogger(__name__)

        logger.info('[COMMANDE CREATE] ===== DÉBUT =====')
        print(f'[COMMANDE CREATE] validated_data: {validated_data}')

        lignes_data = validated_data.pop('lignes')
        app_client_id = validated_data.pop('app_client_id', None)
        passee_par = validated_data.get('livreur')  # vendeur qui passe la commande (téléphone)
        client_nom = validated_data.pop('client_nom', None)

        # Gérer le client: si client est null mais app_client_id fourni
        client = validated_data.get('client')
        if not client and app_client_id:
            print(f'[COMMANDE CREATE] Client null, recherche par app_client_id: {app_client_id}')
            # Essayer de trouver un client existant avec cet app_client_id
            # ou par nom si fourni
            if client_nom:
                # Recherche sur le nom COMPLET (l'app envoie « prénom nom »), jamais approximative :
                # une commande ne doit pas partir sur un autre client.
                client = self._client_par_nom_complet(client_nom, validated_data.get('livreur'))
                if client:
                    print(f'[COMMANDE CREATE] Client trouvé par nom: {client.id} - {client.nom}')
                    validated_data['client'] = client
                else:
                    print(f'[COMMANDE CREATE - WARNING] Aucun client trouvé avec le nom: {client_nom}')
                    # On ne peut pas créer la commande sans client valide
                    raise serializers.ValidationError({
                        'client': f'Client introuvable. Veuillez d\'abord synchroniser le client "{client_nom}".'
                    })

        if not validated_data.get('client'):
            print('[COMMANDE CREATE - ERROR] Client manquant après résolution')
            raise serializers.ValidationError({'client': 'Le client est obligatoire pour créer une commande.'})

        # Auto-assigner la company depuis le client si non fournie
        # DÉSACTIVÉ: Pour que les commandes mobile restent avec company=null et apparaissent dans toutes les interfaces
        # client = validated_data.get('client')
        # if not validated_data.get('company') and client:
        #     if hasattr(client, 'company') and client.company:
        #         validated_data['company'] = client.company
        #     else:
        #         # Fallback: utiliser la première company disponible
        #         from .models import Company
        #         default_company = Company.objects.first()
        #         if default_company:
        #             validated_data['company'] = default_company

        # Laisser company=null pour les commandes mobile (permet le filtre Q(company__isnull=True))
        client = validated_data.get('client')
        print(f'[COMMANDE CREATE] Company fournie: {validated_data.get("company")}, sera laissée à null pour compatibilité filtres')

        # Livreur non fourni : celui du compte qui envoie la commande (téléphone du prévendeur),
        # sinon refus : l'utilisateur du bureau le choisit. Avant : le premier livreur
        # ayant ce client dans ses clients assignés → la commande partait sur l'application
        # d'un autre prévendeur et disparaissait de celle de son auteur.
        if not validated_data.get('livreur'):
            livreur = _livreur_du_compte(self.context.get('request'))
            if livreur is None:
                raise serializers.ValidationError(
                    {'livreur': "Précisez le prévendeur / livreur de la commande (aucune affectation automatique)."})
            validated_data['livreur'] = livreur
            passee_par = livreur

        # Créer la commande d'abord pour calculer le montant total
        # Tournée envoyée par le téléphone : ignorée si inconnue ou si elle appartient à un autre livreur
        from .distribution_models import TourneeMobile
        tournee_id = validated_data.pop('tournee_id', None)
        tournee = TourneeMobile.objects.filter(id=tournee_id).first() if tournee_id else None
        livreur_cmd = validated_data.get('livreur')
        if tournee and livreur_cmd and tournee.livreur_id and tournee.livreur_id != livreur_cmd.id:
            print(f'[COMMANDE CREATE] Tournée {tournee.id} ignorée : elle appartient au livreur {tournee.livreur_id}')
            tournee = None
        validated_data['tournee'] = tournee

        # Vendeur qui passe la commande = livreur envoyé par le téléphone (avant toute
        # affectation automatique ou manuelle à un autre livreur pour la livraison)
        if passee_par is not None:
            validated_data['passee_par'] = passee_par

        commande = CommandeClient.objects.create(**validated_data)

        print(f'[COMMANDE CREATE] Commande créée: id={commande.id}, company={commande.company_id if commande.company else None}, livreur={commande.livreur_id if commande.livreur else None}, client={commande.client_id if commande.client else None}')

        # Créer les lignes de commande. Ligne sans prix (ou à 0) : prix du type de client
        # (Détail, Gros...), le même que « prix_par_type » du catalogue mobile.
        from .distribution_prix_stock import TarifsMobile, prix_unitaire_client
        sans_prix = [l['produit'].id for l in lignes_data if not l.get('prix_unitaire_ht')]
        company_tarifs = commande.company_id or getattr(commande.client, 'company_id', None)
        tarifs = TarifsMobile(company=company_tarifs, produits=sans_prix, avec_promotions=False) if sans_prix else None
        for ligne_data in lignes_data:
            # Retirer les champs calculés s'ils sont présents
            ligne_data.pop('produit_reference', None)
            ligne_data.pop('produit_designation', None)
            # Pour les objets Produit du PrimaryKeyRelatedField
            produit = ligne_data.pop('produit')
            if not ligne_data.get('prix_unitaire_ht'):
                ligne_data['prix_unitaire_ht'] = prix_unitaire_client(produit, client, tarifs)
            LigneCommandeClient.objects.create(
                commande=commande,
                produit=produit,
                **ligne_data
            )

        # Recalculer les totaux à partir des lignes
        commande.calculer_totaux()

        # RÈGLE DE PAIEMENT À LA PRISE DE COMMANDE (choix du client) :
        # - Crédit  → la totalité est à crédit : rien de payé.
        # - Espèces / Chèque → seul le montant indiqué est payé (plafonné au total).
        # - Rien d'indiqué (montant 0) → « non payée ».
        # (Avant : avec « espèces » et 0 DA, la commande était marquée ENTIÈREMENT payée sans
        # aucun argent encaissé.)
        from decimal import Decimal as _D
        type_paiement = commande.type_paiement or 'non_paye'
        montant_paye = commande.montant_paye or _D('0')
        montant_total = commande.montant_total_ttc or _D('0')

        print(f"[COMMANDE] Avant traitement: type_paiement={type_paiement}, montant_paye={montant_paye}, montant_total={montant_total}")

        if type_paiement == 'credit':
            commande.montant_paye = _D('0')
            commande.est_paye = False
            commande.date_paiement = None
        elif montant_paye <= 0 or type_paiement not in ('especes', 'cheque'):
            commande.type_paiement = 'non_paye'
            commande.montant_paye = _D('0')
            commande.est_paye = False
            commande.date_paiement = None
        else:
            commande.montant_paye = min(montant_paye, montant_total)
            commande.est_paye = commande.montant_paye >= montant_total - _D('0.01')
            if not commande.date_paiement:
                commande.date_paiement = timezone.now()

        # Marquer comme synchronisé
        commande.synced_at = timezone.now()
        commande.save()

        # Acompte payé au vendeur à la prise de commande : argent reçu pendant la tournée de la
        # commande, enregistré comme encaissement (compté dans la caisse de cette tournée).
        # Idempotent : une commande n'est créée qu'une fois.
        if (commande.montant_paye or 0) > 0:
            from .distribution_models import EncaissementCommande
            EncaissementCommande.objects.get_or_create(
                app_id=f'acompte-{commande.app_id or commande.pk}',
                defaults=dict(commande=commande, montant=commande.montant_paye,
                              type_paiement=commande.type_paiement,
                              date_paiement=commande.date_paiement or timezone.now(),
                              tournee=commande.tournee),
            )

        print(f"[COMMANDE] Après traitement: est_paye={commande.est_paye}, montant_paye={commande.montant_paye}, date_paiement={commande.date_paiement}")

        return commande

    def update(self, instance, validated_data):
        """Mise à jour d'une commande avec ses lignes.

        Atomique : avant, les lignes étaient supprimées puis recréées hors transaction, et
        une erreur pendant la recréation laissait la commande SANS AUCUNE ligne.
        """
        from django.db import transaction
        with transaction.atomic():
            return self._update(instance, validated_data)

    def _update(self, instance, validated_data):
        import logging
        logger = logging.getLogger(__name__)

        print(f"[COMMANDE UPDATE] ===== DÉBUT UPDATE =====")
        print(f"[COMMANDE UPDATE] Commande ID: {instance.id}")
        print(f"[COMMANDE UPDATE] Data reçue: {validated_data}")

        # Extraire les lignes si présentes
        lignes_data = validated_data.pop('lignes', None)
        # La tournée d'une commande est fixée à sa création : une modification ne la change pas
        validated_data.pop('tournee_id', None)
        # L'argent payé ne se modifie PAS ici : seul l'enregistrement d'un paiement (acompte à la
        # commande, « encaisser », livraison réduite) le change, avec contrôle du montant, trace
        # et passage en caisse. (Avant : « montant_paye = 999 » était accepté sans aucun
        # encaissement : commande soldée, argent absent de la caisse.)
        for champ_argent in ('montant_paye', 'est_paye', 'date_paiement'):
            if champ_argent in validated_data:
                print(f"[COMMANDE UPDATE] Champ '{champ_argent}' ignoré (modifiable uniquement par un paiement)")
                validated_data.pop(champ_argent)

        # Mettre à jour les champs de base
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
            print(f"[COMMANDE UPDATE] Champ '{attr}' mis à jour: {value}")

        # Mettre à jour les lignes si fournies
        if lignes_data is not None:
            print(f"[COMMANDE UPDATE] Nombre de lignes à traiter: {len(lignes_data)}")

            # Compter les lignes avant suppression
            nb_lignes_avant = instance.lignes.count()
            print(f"[COMMANDE UPDATE] Lignes avant suppression: {nb_lignes_avant}")

            # Prix des lignes existantes : repli si une ligne reçue n'a pas de prix
            anciens_prix = {
                l.produit_id: (l.prix_unitaire_ht, l.taux_tva) for l in instance.lignes.all()
            }
            # Quantités commandées au départ : conservées malgré la suppression / recréation des lignes
            anciennes_lignes = {l.produit_id: l for l in instance.lignes.select_related('produit')}
            produits_recus = {getattr(ld.get('produit'), 'id', ld.get('produit')) for ld in lignes_data}
            for pid, ancienne in anciennes_lignes.items():
                if pid not in produits_recus:
                    instance.noter_ligne_retiree(ancienne)

            # Supprimer les anciennes lignes
            instance.lignes.all().delete()

            # Vérifier que les lignes sont supprimées
            nb_lignes_apres_delete = instance.lignes.count()
            print(f"[COMMANDE UPDATE] Lignes après suppression: {nb_lignes_apres_delete}")

            # Créer les nouvelles lignes
            lignes_creees = []
            for idx, ligne_data in enumerate(lignes_data):
                print(f"[COMMANDE UPDATE] ===== Ligne {idx} =====")
                print(f"[COMMANDE UPDATE] Données brutes reçues: {ligne_data}")
                print(f"[COMMANDE UPDATE] Type de ligne_data: {type(ligne_data)}")
                print(f"[COMMANDE UPDATE] Clés disponibles: {ligne_data.keys() if hasattr(ligne_data, 'keys') else 'N/A'}")

                # Retirer les champs calculés s'ils sont présents
                ligne_data.pop('produit_reference', None)
                ligne_data.pop('produit_designation', None)
                ligne_data.pop('produit_image', None)

                # Pour les objets Produit du PrimaryKeyRelatedField
                produit = ligne_data.pop('produit')
                print(f"[COMMANDE UPDATE] Produit ID: {produit.id if hasattr(produit, 'id') else produit}")

                # Log des données avant création
                print(f"[COMMANDE UPDATE] Données après nettoyage: {ligne_data}")
                print(f"[COMMANDE UPDATE] Prix dans ligne_data: prix_unitaire_ht={ligne_data.get('prix_unitaire_ht', 'NON TROUVÉ')}")

                if ligne_data.get('prix_unitaire_ht') is None:
                    if produit.id not in anciens_prix:
                        raise serializers.ValidationError({
                            'lignes': f"Prix unitaire manquant pour le produit {produit.id}."
                        })
                    ligne_data['prix_unitaire_ht'] = anciens_prix[produit.id][0]
                    if ligne_data.get('taux_tva') is None:
                        ligne_data['taux_tva'] = anciens_prix[produit.id][1]

                ancienne = anciennes_lignes.get(produit.id)
                if ancienne is not None:
                    ligne_data['quantite_commandee'] = (ancienne.quantite_commandee
                                                        if ancienne.quantite_commandee is not None else ancienne.quantite)
                else:
                    ligne_data['quantite_commandee'] = instance.reprendre_ligne_retiree(produit.id)
                nouvelle_ligne = LigneCommandeClient.objects.create(
                    commande=instance,
                    produit=produit,
                    **ligne_data
                )

                print(f"[COMMANDE UPDATE] Ligne {idx} créée - ID: {nouvelle_ligne.id}, "
                          f"Qté: {nouvelle_ligne.quantite}, Prix HT: {nouvelle_ligne.prix_unitaire_ht}, "
                          f"Montant HT: {nouvelle_ligne.montant_ht}, Montant TTC: {nouvelle_ligne.montant_ttc}")

                lignes_creees.append(nouvelle_ligne)

            # Vérifier le nombre de lignes après création
            nb_lignes_finales = instance.lignes.count()
            print(f"[COMMANDE UPDATE] Lignes après création: {nb_lignes_finales}")

            CommandeClient.objects.filter(pk=instance.pk).update(lignes_retirees=instance.lignes_retirees or [])

            # Recalculer les totaux
            print(f"[COMMANDE UPDATE] Appel de calculer_totaux()")
            instance.calculer_totaux()

            # Recharger depuis la DB pour voir les nouvelles valeurs
            instance.refresh_from_db()
            print(f"[COMMANDE UPDATE] Après calculer_totaux - Total HT: {instance.montant_total_ht}, "
                      f"Total TTC: {instance.montant_total_ttc}")

        # « Payée » suit toujours l'argent réellement payé (ex. lignes modifiées → nouveau total)
        from decimal import Decimal as _D
        instance.est_paye = (instance.montant_paye or _D('0')) >= (instance.montant_total_ttc or _D('0')) - _D('0.01')             and (instance.montant_total_ttc or _D('0')) > 0

        # Sauvegarder l'instance
        instance.synced_at = timezone.now()
        instance.save()

        print(f"[COMMANDE UPDATE] ===== FIN UPDATE =====")
        print(f"[COMMANDE UPDATE] Valeurs finales - HT: {instance.montant_total_ht}, TTC: {instance.montant_total_ttc}")

        return instance


class RapportCaisseCreateSerializer(serializers.ModelSerializer):
    """Serializer pour créer/mettre à jour un rapport de caisse depuis l'app mobile"""
    depenses = DepenseTourneeSerializer(many=True, required=False)

    class Meta:
        model = RapportCaisseMobile
        fields = [
            'tournee', 'fonds_depart',
            'total_especes', 'total_cartes', 'total_cheques', 'total_credits',
            'carburant', 'reparations', 'autres_depenses',
            'solde_final_reel', 'justification_ecart',
            'notes_anomalies', 'depenses', 'detail_billets'
        ]
        # tournee est unique (un rapport par tournée) : la création ci-dessous met à jour
        # le rapport existant au lieu d'échouer (renvoi du téléphone après coupure réseau)
        extra_kwargs = {'tournee': {'validators': []}}

    def create(self, validated_data):
        existant = RapportCaisseMobile.objects.filter(tournee=validated_data.get('tournee')).first()
        if existant:
            return self.update(existant, validated_data)
        depenses_data = validated_data.pop('depenses', [])
        rapport = RapportCaisseMobile.objects.create(**validated_data)

        for depense_data in depenses_data:
            DepenseTourneeMobile.objects.create(rapport_caisse=rapport, **depense_data)

        # Calculer les totaux
        rapport.calculer_totaux()

        return rapport

    def update(self, instance, validated_data):
        depenses_data = validated_data.pop('depenses', None)

        # Mettre à jour les champs
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()

        # Mettre à jour les dépenses si fournies
        if depenses_data is not None:
            # Supprimer les anciennes dépenses
            instance.depenses.all().delete()
            # Créer les nouvelles
            for depense_data in depenses_data:
                DepenseTourneeMobile.objects.create(rapport_caisse=instance, **depense_data)

        # Recalculer les totaux
        instance.calculer_totaux()

        return instance


# ========================================
# TODO: Serializers for BonLivraisonVan removed - models not yet created
# Re-add when BonLivraisonVan and LigneBonLivraisonVan models are implemented


# ========================================
# Planning Hebdomadaire
# ========================================

class PlanningHebdomadaireSerializer(serializers.ModelSerializer):
    """Serializer pour PlanningHebdomadaire"""
    livreur_nom = serializers.CharField(source='livreur.nom', read_only=True)
    livreur_matricule = serializers.CharField(source='livreur.matricule', read_only=True)
    code_prix_libelle = serializers.CharField(source='code_prix.libelle', read_only=True, allow_null=True)
    code_prix_code = serializers.CharField(source='code_prix.code', read_only=True, allow_null=True)
    jour_semaine_display = serializers.CharField(source='get_jour_semaine_display', read_only=True)
    created_by_username = serializers.CharField(source='created_by.username', read_only=True, allow_null=True)

    class Meta:
        from .distribution_models import PlanningHebdomadaire
        model = PlanningHebdomadaire
        fields = [
            'id', 'company', 'livreur', 'livreur_nom', 'livreur_matricule',
            'jour_semaine', 'jour_semaine_display',
            'code_prix', 'code_prix_libelle', 'code_prix_code',
            'is_active', 'date_debut', 'date_fin', 'notes',
            'created_by', 'created_by_username',
            'created_at', 'updated_at'
        ]
        read_only_fields = ['created_at', 'updated_at']


class PlanningHebdomadaireCreateSerializer(serializers.ModelSerializer):
    """Serializer pour créer un planning hebdomadaire"""
    company = serializers.PrimaryKeyRelatedField(
        queryset=Company.objects.all(),
        required=False,
        allow_null=True
    )

    class Meta:
        from .distribution_models import PlanningHebdomadaire
        model = PlanningHebdomadaire
        fields = [
            'company', 'livreur', 'jour_semaine', 'code_prix',
            'is_active', 'date_debut', 'date_fin', 'notes'
        ]

    def create(self, validated_data):
        from .distribution_models import PlanningHebdomadaire

        # Auto-assigner created_by si disponible dans le contexte
        request = self.context.get('request')
        if request and hasattr(request, 'user'):
            validated_data['created_by'] = request.user

        # Auto-assigner company si disponible dans le contexte
        if not validated_data.get('company') and request and hasattr(request, 'company'):
            validated_data['company'] = request.company

        return PlanningHebdomadaire.objects.create(**validated_data)


# ========================================
# Configuration Client-Livreur Hebdomadaire
# ========================================

class ClientLivreurHebdoSerializer(serializers.ModelSerializer):
    """Serializer pour ClientLivreurHebdo"""
    client_nom = serializers.SerializerMethodField()
    client_code = serializers.CharField(source='client.code_client', read_only=True)
    client_telephone = serializers.CharField(source='client.telephone', read_only=True)
    client_adresse = serializers.CharField(source='client.adresse', read_only=True)
    client_lat = serializers.DecimalField(source='client.lat', max_digits=10, decimal_places=7, read_only=True, allow_null=True)
    client_lng = serializers.DecimalField(source='client.lng', max_digits=10, decimal_places=7, read_only=True, allow_null=True)
    livreur_nom = serializers.CharField(source='livreur.nom', read_only=True)
    livreur_matricule = serializers.CharField(source='livreur.matricule', read_only=True)
    jour_semaine_display = serializers.CharField(source='get_jour_semaine_display', read_only=True)
    created_by_username = serializers.CharField(source='created_by.username', read_only=True, allow_null=True)

    def get_client_nom(self, obj):
        """Retourne le nom complet du client (nom + prénom)"""
        if obj.client:
            nom = obj.client.nom or ''
            prenom = obj.client.prenom or ''
            full_name = f"{nom} {prenom}".strip()
            return full_name if full_name else f"Client #{obj.client.id}"
        return "Client inconnu"

    class Meta:
        model = ClientLivreurHebdo
        fields = [
            'id', 'company', 'client', 'client_nom', 'client_code',
            'client_telephone', 'client_adresse', 'client_lat', 'client_lng',
            'livreur', 'livreur_nom', 'livreur_matricule',
            'jour_semaine', 'jour_semaine_display', 'ordre_passage',
            'is_active', 'date_debut', 'date_fin', 'notes',
            'created_by', 'created_by_username',
            'created_at', 'updated_at'
        ]
        read_only_fields = ['created_at', 'updated_at']


class ClientLivreurHebdoCreateSerializer(serializers.ModelSerializer):
    """Serializer pour créer une configuration client-livreur hebdomadaire"""

    class Meta:
        model = ClientLivreurHebdo
        fields = [
            'client', 'livreur', 'jour_semaine',
            'ordre_passage', 'is_active', 'date_debut', 'date_fin', 'notes'
        ]
        extra_kwargs = {
            'ordre_passage': {'required': False, 'allow_null': True},
            'is_active': {'required': False, 'default': True},
            'date_debut': {'required': False, 'allow_null': True},
            'date_fin': {'required': False, 'allow_null': True},
            'notes': {'required': False, 'allow_blank': True},
        }


# ==========================================
# OBJECTIFS MENSUELS DES VENDEURS
# ==========================================

class ObjectifVendeurSerializer(serializers.ModelSerializer):
    """Objectif mensuel de CA d'un vendeur + suivi (CA realise, taux de reussite)."""
    livreur_nom = serializers.CharField(source='livreur.nom', read_only=True)
    livreur_matricule = serializers.CharField(source='livreur.matricule', read_only=True)
    entrepot_code = serializers.CharField(source='entrepot.code', read_only=True, allow_null=True)
    entrepot_nom = serializers.CharField(source='entrepot.name', read_only=True, allow_null=True)
    categorie_nom = serializers.CharField(source='categorie.nom', read_only=True, allow_null=True)
    type_perimetre_display = serializers.CharField(source='get_type_perimetre_display', read_only=True)
    mois_display = serializers.CharField(source='get_mois_display', read_only=True)
    perimetre_label = serializers.CharField(read_only=True)
    ca_realise = serializers.SerializerMethodField()
    reste = serializers.SerializerMethodField()
    taux_reussite = serializers.SerializerMethodField()
    atteint = serializers.SerializerMethodField()

    class Meta:
        from .distribution_models import ObjectifVendeur
        model = ObjectifVendeur
        fields = [
            'id', 'livreur', 'livreur_nom', 'livreur_matricule',
            'annee', 'mois', 'mois_display',
            'type_perimetre', 'type_perimetre_display',
            'entrepot', 'entrepot_code', 'entrepot_nom',
            'categorie', 'categorie_nom', 'perimetre_label',
            'montant_objectif', 'note',
            'ca_realise', 'reste', 'taux_reussite', 'atteint',
            'company', 'created_at', 'updated_at',
        ]
        read_only_fields = ['company', 'created_at', 'updated_at']
        extra_kwargs = {
            'entrepot': {'required': False, 'allow_null': True},
            'categorie': {'required': False, 'allow_null': True},
            'note': {'required': False, 'allow_blank': True},
        }

    # Le suivi est calcule une fois par objet (3 champs derives)
    def _suivi(self, obj):
        cache = self.context.setdefault('_suivi_cache', {})
        if obj.pk not in cache:
            cache[obj.pk] = obj.get_suivi()
        return cache[obj.pk]

    def get_ca_realise(self, obj):
        return float(self._suivi(obj)['ca_realise'])

    def get_reste(self, obj):
        return float(self._suivi(obj)['reste'])

    def get_taux_reussite(self, obj):
        return self._suivi(obj)['taux_reussite']

    def get_atteint(self, obj):
        return self._suivi(obj)['atteint']

    def validate(self, attrs):
        type_perimetre = attrs.get('type_perimetre', getattr(self.instance, 'type_perimetre', None))
        entrepot = attrs.get('entrepot', getattr(self.instance, 'entrepot', None))
        categorie = attrs.get('categorie', getattr(self.instance, 'categorie', None))
        mois = attrs.get('mois', getattr(self.instance, 'mois', None))
        montant = attrs.get('montant_objectif', getattr(self.instance, 'montant_objectif', None))
        errors = {}
        if type_perimetre == 'entrepot':
            if not entrepot:
                errors['entrepot'] = "Choisissez l'entrepôt / gamme de l'objectif."
            attrs['categorie'] = None
        elif type_perimetre == 'categorie':
            if not categorie:
                errors['categorie'] = "Choisissez le type de produit de l'objectif."
            attrs['entrepot'] = None
        if mois is not None and not 1 <= int(mois) <= 12:
            errors['mois'] = 'Le mois doit être compris entre 1 et 12.'
        if montant is not None and montant <= 0:
            errors['montant_objectif'] = "L'objectif doit être strictement positif."
        if errors:
            raise serializers.ValidationError(errors)

        # Un seul objectif par vendeur, mois et perimetre
        from .distribution_models import ObjectifVendeur
        livreur = attrs.get('livreur', getattr(self.instance, 'livreur', None))
        annee = attrs.get('annee', getattr(self.instance, 'annee', None))
        if livreur is not None and annee is not None and mois is not None:
            qs = ObjectifVendeur.objects.filter(livreur=livreur, annee=annee, mois=mois, type_perimetre=type_perimetre)
            qs = qs.filter(entrepot=entrepot) if type_perimetre == 'entrepot' else qs.filter(categorie=categorie)
            if self.instance is not None:
                qs = qs.exclude(pk=self.instance.pk)
            if qs.exists():
                raise serializers.ValidationError({
                    'non_field_errors': ["Un objectif existe déjà pour ce vendeur, ce périmètre et ce mois. Modifiez-le plutôt."]
                })
        return attrs
