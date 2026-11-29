from rest_framework import serializers
from .models import *
from decimal import Decimal
from django.contrib.auth.models import User

# Serializers pour Multi-Tenancy
class CompanySerializer(serializers.ModelSerializer):
    """Serializer pour les entreprises/organisations"""
    users_count = serializers.SerializerMethodField()

    class Meta:
        model = Company
        fields = ['id', 'name', 'code', 'email', 'telephone', 'adresse',
                 'tax_id', 'is_active', 'users_count', 'created_at', 'updated_at']
        read_only_fields = ['created_at', 'updated_at']

    def get_users_count(self, obj):
        """Nombre d'utilisateurs dans cette entreprise"""
        return obj.users.count()


class UserProfileSerializer(serializers.ModelSerializer):
    """Serializer pour les profils utilisateurs"""
    username = serializers.CharField(source='user.username', read_only=True)
    email = serializers.CharField(source='user.email', read_only=True)
    full_name = serializers.SerializerMethodField()
    company_name = serializers.CharField(source='company.name', read_only=True)

    class Meta:
        model = UserProfile
        fields = ['id', 'user', 'username', 'email', 'full_name',
                 'company', 'company_name', 'role', 'created_at']
        read_only_fields = ['created_at']

    def get_full_name(self, obj):
        """Nom complet de l'utilisateur"""
        return f"{obj.user.first_name} {obj.user.last_name}".strip() or obj.user.username


# Serializers pour les Catégories
class CategorieSerializer(serializers.ModelSerializer):
    parent_nom = serializers.SerializerMethodField()
    full_path = serializers.SerializerMethodField()
    products_count = serializers.SerializerMethodField()
    sous_categories_count = serializers.SerializerMethodField()

    # Index de TOUTES les catégories + nombre de produits actifs par catégorie, calculé une
    # seule fois (2 requêtes) au lieu de relire parents / enfants / produits ligne par ligne.
    def _index(self):
        idx = self.context.get('_categories_index')
        if idx is None:
            from django.db.models import Count
            cats = {c['id']: c for c in Categorie.objects.values('id', 'nom', 'parent_id', 'is_active')}
            enfants = {}
            for c in cats.values():
                if c['parent_id'] is not None and c['is_active']:
                    enfants.setdefault(c['parent_id'], []).append(c['id'])
            nb = dict(Produit.objects.filter(is_active=True, categorie__isnull=False)
                      .values_list('categorie').annotate(n=Count('id')))
            idx = {'cats': cats, 'enfants': enfants, 'nb': nb}
            self.context['_categories_index'] = idx
        return idx

    def get_parent_nom(self, obj):
        p = self._index()['cats'].get(obj.parent_id)
        return p['nom'] if p else None

    def to_representation(self, instance):
        data = super().to_representation(instance)
        if instance.parent_id is None:
            data.pop('parent_nom', None)   # comme avant : clé absente pour une catégorie racine
        return data

    def get_full_path(self, obj):
        cats = self._index()['cats']
        chemin, vus, pid = [obj.nom], {obj.id}, obj.parent_id
        while pid is not None and pid in cats and pid not in vus:
            vus.add(pid)
            chemin.insert(0, cats[pid]['nom'])
            pid = cats[pid]['parent_id']
        return " > ".join(chemin)

    def get_products_count(self, obj):
        idx = self._index()
        total, pile, vus = 0, [obj.id], set()
        while pile:
            cid = pile.pop()
            if cid in vus:
                continue
            vus.add(cid)
            total += idx['nb'].get(cid, 0)
            pile.extend(idx['enfants'].get(cid, []))
        return total
    
    class Meta:
        model = Categorie
        fields = ['id', 'nom', 'description', 'parent', 'parent_nom', 'full_path', 
                 'couleur', 'icone', 'is_active', 'products_count', 'sous_categories_count', 'created_at']
    
    def get_sous_categories_count(self, obj):
        return len(self._index()['enfants'].get(obj.id, []))

class CategorieTreeSerializer(serializers.ModelSerializer):
    """Serializer pour affichage hiérarchique des catégories"""
    sous_categories = serializers.SerializerMethodField()
    products_count = serializers.CharField(source='get_products_count', read_only=True)
    
    class Meta:
        model = Categorie
        fields = ['id', 'nom', 'description', 'couleur', 'icone', 'is_active', 
                 'products_count', 'sous_categories']
    
    def get_sous_categories(self, obj):
        if obj.sous_categories.filter(is_active=True).exists():
            return CategorieTreeSerializer(obj.sous_categories.filter(is_active=True), many=True).data
        return []

from django.contrib.auth.models import Group, Permission
from .models import AuditLog

class GroupSerializer(serializers.ModelSerializer):
    permissions = serializers.PrimaryKeyRelatedField(queryset=Permission.objects.all(), many=True, required=False)

    class Meta:
        model = Group
        fields = ['id', 'name', 'permissions']

class PermissionSerializer(serializers.ModelSerializer):
    class Meta:
        model = Permission
        fields = ['id', 'codename', 'name', 'content_type']

class AuditLogSerializer(serializers.ModelSerializer):
    actor_username = serializers.CharField(source='actor.username', read_only=True)

    class Meta:
        model = AuditLog
        fields = ['id', 'created_at', 'actor', 'actor_username', 'action', 'target_model', 'target_id', 'target_repr', 'metadata', 'ip_address', 'user_agent']
        read_only_fields = fields

class UserSerializer(serializers.ModelSerializer):
    groups = serializers.PrimaryKeyRelatedField(queryset=Group.objects.all(), many=True, required=False)
    group_names = serializers.SlugRelatedField(source='groups', slug_field='name', read_only=True, many=True)

    class Meta:
        model = User
        fields = ['id', 'username', 'password', 'email', 'first_name', 'last_name', 'is_active', 'is_staff', 'groups', 'group_names']
        extra_kwargs = {
            'password': {'write_only': True, 'required': False}
        }

    def create(self, validated_data):
        groups = validated_data.pop('groups', [])
        password = validated_data.pop('password', None)
        user = User(**validated_data)
        if password:
            user.set_password(password)
        else:
            user.set_unusable_password()
        user.save()
        if groups:
            user.groups.set(groups)
        return user

    def update(self, instance, validated_data):
        groups = validated_data.pop('groups', None)
        password = validated_data.pop('password', None)
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        if password:
            instance.set_password(password)
        instance.save()
        if groups is not None:
            instance.groups.set(groups)
        return instance

# Serializers pour les Devises et Taux de Change
class CurrencySerializer(serializers.ModelSerializer):
    class Meta:
        model = Currency
        fields = ['id', 'code', 'name', 'symbol', 'is_default', 'is_active']

class ExchangeRateSerializer(serializers.ModelSerializer):
    from_currency_code = serializers.CharField(source='from_currency.code', read_only=True)
    to_currency_code = serializers.CharField(source='to_currency.code', read_only=True)
    from_currency_symbol = serializers.CharField(source='from_currency.symbol', read_only=True)
    to_currency_symbol = serializers.CharField(source='to_currency.symbol', read_only=True)

    class Meta:
        model = ExchangeRate
        fields = ['id', 'from_currency', 'to_currency', 'from_currency_code', 'to_currency_code',
                 'from_currency_symbol', 'to_currency_symbol', 'rate', 'date', 'is_active']

    def validate_rate(self, value):
        if value is None or value <= 0:
            raise serializers.ValidationError(
                "Taux invalide. Pour corriger : saisissez un nombre supérieur à 0 (ex. 150).")
        return value

    def validate(self, attrs):
        de = attrs.get('from_currency', getattr(self.instance, 'from_currency', None))
        vers = attrs.get('to_currency', getattr(self.instance, 'to_currency', None))
        if de is not None and de == vers:
            raise serializers.ValidationError(
                "Les deux devises sont identiques. Pour corriger : choisissez deux devises différentes.")
        return attrs

# Serializers pour les Codes de Prix et Types de Prix
def _code_unique_dans_entreprise(serializer, modele, value):
    """Un code (DETAIL, STANDARD…) ne peut exister qu'une fois parmi les codes visibles par
    l'entreprise (les siens + les anciens codes partagés)."""
    from .tenant import entreprise_de
    request = serializer.context.get('request')
    company = entreprise_de(request)
    if company is None and getattr(serializer.instance, 'company_id', None):
        company = serializer.instance.company
    qs = modele.pour_entreprise(company).filter(code__iexact=value)
    if serializer.instance is not None:
        qs = qs.exclude(pk=serializer.instance.pk)
    if qs.exists():
        raise serializers.ValidationError('Ce code existe déjà.')
    return value


class CodePrixSerializer(serializers.ModelSerializer):
    """Serializer pour les codes promotionnels (STANDARD, AID, RAMADAN, etc.)"""
    nombre_tournees = serializers.SerializerMethodField()

    class Meta:
        model = CodePrix
        fields = ['id', 'code', 'libelle', 'description', 'date_debut', 'date_fin',
                 'ordre', 'is_default', 'is_active', 'created_at', 'nombre_tournees']

    def get_nombre_tournees(self, obj):
        return obj.tournees.count()

    def validate_code(self, value):
        return _code_unique_dans_entreprise(self, CodePrix, value)

class TypePrixSerializer(serializers.ModelSerializer):
    nombre_prix = serializers.SerializerMethodField()

    class Meta:
        model = TypePrix
        fields = ['id', 'code', 'libelle', 'description', 'ordre', 'is_default', 'is_active',
                 'created_at', 'nombre_prix']

    def get_nombre_prix(self, obj):
        return obj.prix.filter(is_active=True).count()

    def validate_code(self, value):
        return _code_unique_dans_entreprise(self, TypePrix, value)

    def _entreprise_a_son_defaut(self):
        """Vrai si l'entreprise de l'utilisateur a son propre type par défaut (calculé une fois
        par requête : le contexte est partagé par toute la liste)."""
        cle = '_typeprix_defaut_propre'
        if cle not in self.context:
            from .tenant import entreprise_de
            company = entreprise_de(self.context.get('request'))
            self.context[cle] = bool(company is not None and TypePrix.objects.filter(
                company=company, is_default=True).exists())
        return self.context[cle]

    def to_representation(self, obj):
        data = super().to_representation(obj)
        # Un seul type « par défaut » par entreprise : le sien passe avant l'ancien type partagé
        # (comme TypePrix.get_default). Avant : DETAIL partagé restait aussi « par défaut ».
        if data.get('is_default') and obj.company_id is None and self._entreprise_a_son_defaut():
            data['is_default'] = False
        return data

class PrixProduitSerializer(serializers.ModelSerializer):
    code_prix_libelle = serializers.CharField(source='code_prix.libelle', read_only=True, allow_null=True)
    code_prix_code = serializers.CharField(source='code_prix.code', read_only=True, allow_null=True)
    type_prix_libelle = serializers.CharField(source='type_prix.libelle', read_only=True)
    type_prix_code = serializers.CharField(source='type_prix.code', read_only=True)
    produit_reference = serializers.CharField(source='produit.reference', read_only=True)
    produit_designation = serializers.CharField(source='produit.designation', read_only=True)
    currency_code = serializers.CharField(source='currency.code', read_only=True)
    currency_symbol = serializers.CharField(source='currency.symbol', read_only=True)
    prix_formatted = serializers.SerializerMethodField()
    is_valid = serializers.SerializerMethodField()

    class Meta:
        model = PrixProduit
        fields = ['id', 'produit', 'produit_reference', 'produit_designation',
                 'code_prix', 'code_prix_libelle', 'code_prix_code',
                 'type_prix', 'type_prix_libelle', 'type_prix_code',
                 'prix', 'currency', 'currency_code', 'currency_symbol', 'prix_formatted',
                 'quantite_min', 'is_active', 'is_valid', 'created_at', 'updated_at']

    def get_prix_formatted(self, obj):
        currency = obj.get_effective_currency()
        symbol = currency.symbol if currency else 'DA'
        return f"{obj.prix} {symbol}"

    def get_is_valid(self, obj):
        return obj.is_valid_now()

class FournisseurSerializer(serializers.ModelSerializer):
    class Meta:
        model = Fournisseur
        fields = ('id','libelle', 'telephone','email','adresse', 'nif', 'nis', 'ai', 'rc')
class _ConditionnementIntField(serializers.IntegerField):
    """Champ entier non-modele : lu via une methode du Produit, ecrit dans le
    Conditionnement actif (voir ProduitSerializer._save_conditionnement)."""
    def __init__(self, getter, **kwargs):
        self._getter = getter
        kwargs.setdefault('required', False)
        kwargs.setdefault('allow_null', True)
        kwargs.setdefault('min_value', 1)
        super().__init__(**kwargs)

    def get_attribute(self, instance):
        return getattr(instance, self._getter)()


class ProduitSerializer(serializers.ModelSerializer):
    stock_mouvements = serializers.SerializerMethodField()
    # Conditionnement : le stock reste en unites, ces champs alimentent le modele
    # Conditionnement (unites par carton, cartons par colis) du produit.
    unites_par_carton = _ConditionnementIntField('get_unites_par_carton')
    cartons_par_colis = _ConditionnementIntField('get_cartons_par_colis')
    currency_code = serializers.CharField(source='currency.code', read_only=True)
    currency_symbol = serializers.CharField(source='currency.symbol', read_only=True)
    prix_formatted = serializers.SerializerMethodField()
    categorie_nom = serializers.CharField(source='categorie.nom', read_only=True)
    categorie_path = serializers.CharField(source='categorie.get_full_path', read_only=True)
    fournisseur_nom = serializers.CharField(source='fournisseur.libelle', read_only=True, allow_null=True)
    entrepot_rattachement_nom = serializers.CharField(source='entrepot_rattachement.name', read_only=True, allow_null=True)
    stock_status = serializers.SerializerMethodField()
    stock_status_display = serializers.CharField(source='get_stock_status_display', read_only=True)
    stock_class = serializers.CharField(source='get_stock_class', read_only=True)
    prix_multiples = PrixProduitSerializer(many=True, read_only=True)
    nombre_prix = serializers.SerializerMethodField()

    class Meta:
        model = Produit
        fields = (
            'id', 'reference', 'code_barre', 'designation', 'description', 'image',
            'categorie', 'categorie_nom', 'categorie_path',
            'prixU', 'currency', 'currency_code', 'currency_symbol', 'prix_formatted',
            'quantite', 'seuil_alerte', 'seuil_critique', 'unite_mesure',
            'unites_par_carton', 'cartons_par_colis',
            'fournisseur', 'fournisseur_nom',
            'entrepot_rattachement', 'entrepot_rattachement_nom',
            'stock_mouvements', 'stock_status', 'stock_status_display', 'stock_class',
            'prix_multiples', 'nombre_prix',
            'company',  # IMPORTANT: Inclure company pour préserver l'affectation lors de l'édition
            'is_active', 'created_at', 'updated_at'
        )
        extra_kwargs = {
            'fournisseur': {'required': False, 'allow_null': True},
            'entrepot_rattachement': {'required': False, 'allow_null': True},
            'company': {'required': False, 'allow_null': True},  # Company optionnelle pour compatibilité
            'quantite': {'required': False, 'default': 0},
            'description': {'required': False, 'allow_blank': True},
            'image': {'required': False, 'allow_null': True},
            'currency': {'required': False, 'allow_null': True},
            'seuil_alerte': {'required': False},
            'seuil_critique': {'required': False},
            'unite_mesure': {'required': False},
            # IMPORTANT: en envoi multipart (avec image), un BooleanField absent est lu
            # comme False par DRF -> le produit serait cree inactif et donc invisible.
            'is_active': {'required': False, 'default': True},
        }

    def validate_image(self, image):
        """Validation serveur de la taille de l'image. Avant, seule la limite JS
        existait : un appel API direct pouvait envoyer n'importe quelle taille jusqu'au
        plafond Nginx."""
        if image is None:
            return image
        from django.conf import settings
        max_size = settings.PRODUIT_IMAGE_MAX_SIZE
        size = getattr(image, 'size', None)
        if size is not None and size > max_size:
            raise serializers.ValidationError(
                f"L'image est trop grande ({size / 1024 / 1024:.2f} MB). "
                f"Taille maximale : {settings.PRODUIT_IMAGE_MAX_SIZE_MB} MB."
            )
        return image

    def validate(self, attrs):
        """Verifie l'unicite (company, reference) et (company, code_barre) AVANT
        l'insertion, produits inactifs inclus, pour renvoyer un 400 clair au lieu
        d'une IntegrityError (500)."""
        request = self.context.get('request')
        company = attrs.get('company')
        if company is None and request is not None and getattr(request, 'company', None) is not None:
            company = request.company
        if company is None and self.instance is not None:
            company = self.instance.company

        errors = {}
        # Le formulaire produit exige toujours un code-barres (seul l'import accepte un
        # produit sans code-barres, enregistré à NULL ; un tel produit reste modifiable
        # sans en ajouter un).
        if 'code_barre' in attrs or (self.instance is None and not self.partial):
            cb = attrs.get('code_barre')
            cb = str(cb).strip() if cb is not None else ''
            sans_cb_autorise = self.instance is not None and not self.instance.code_barre
            if not cb and not sans_cb_autorise:
                errors['code_barre'] = "Le code-barres est obligatoire : saisissez-le ou scannez-le."
            elif 'code_barre' in attrs:
                attrs['code_barre'] = cb or None
        for field, label in (('reference', 'cette référence'), ('code_barre', 'ce code-barres')):
            value = attrs.get(field)
            if value in (None, ''):
                continue
            qs = Produit.objects.filter(company=company, **{field: value})
            if self.instance is not None:
                qs = qs.exclude(pk=self.instance.pk)
            existing = qs.first()
            if existing is not None:
                msg = f"Un produit avec {label} existe déjà ({existing.designation})."
                if not existing.is_active:
                    msg += " Il est désactivé : réactivez-le ou choisissez une autre valeur."
                errors[field] = msg
        if errors:
            raise serializers.ValidationError(errors)
        return attrs

    _COND_FIELDS = ('unites_par_carton', 'cartons_par_colis')

    def _pop_conditionnement(self, validated_data):
        """Retire les champs conditionnement de validated_data ; retourne (present, valeurs)."""
        present = any(f in validated_data for f in self._COND_FIELDS)
        values = {f: validated_data.pop(f, None) for f in self._COND_FIELDS}
        return present, values

    def _save_conditionnement(self, produit, present, values):
        """Cree ou met a jour le Conditionnement actif du produit. Un champ absent
        n'est pas touche ; null revient a 1 (pas de carton / pas de colis)."""
        if not present:
            return
        cond = produit.get_conditionnement_actif()
        upc = values.get('unites_par_carton')
        cpc = values.get('cartons_par_colis')
        if cond is None:
            if (upc or 1) <= 1 and (cpc or 1) <= 1:
                return  # rien a enregistrer
            cond = Conditionnement(produit=produit)
        if 'unites_par_carton' in self.initial_data or upc is not None:
            cond.unites_par_carton = upc or 1
        if 'cartons_par_colis' in self.initial_data or cpc is not None:
            cond.cartons_par_colis = cpc or 1
        cond.is_active = True
        cond.save()
        # Invalider un eventuel cache prefetch pour que la reponse soit a jour
        cache = getattr(produit, '_prefetched_objects_cache', None)
        if cache and 'conditionnements' in cache:
            del cache['conditionnements']

    def create(self, validated_data):
        present, values = self._pop_conditionnement(validated_data)
        produit = super().create(validated_data)
        self._save_conditionnement(produit, present, values)
        return produit

    def update(self, instance, validated_data):
        present, values = self._pop_conditionnement(validated_data)
        produit = super().update(instance, validated_data)
        self._save_conditionnement(produit, present, values)
        return produit

    def get_stock_mouvements(self, obj):
        # Utilise le cache de prefetch_related('mouvements') du queryset plutôt qu'un
        # .aggregate() qui ré-exécute une requête SQL par produit (N+1).
        return sum(m.delta for m in obj.mouvements.all())

    def get_prix_formatted(self, obj):
        currency = obj.currency or Currency.get_default()
        symbol = currency.symbol if currency else 'DA'
        return f"{obj.prixU} {symbol}"

    def get_stock_status(self, obj):
        return obj.get_stock_status()

    def get_nombre_prix(self, obj):
        # Idem: .filter().count() ignorerait le cache de prefetch_related('prix_multiples').
        return sum(1 for p in obj.prix_multiples.all() if p.is_active)

class ClientSerializer(serializers.ModelSerializer):
    produits = ProduitSerializer(many=True, read_only=True)
    secteur_nom = serializers.CharField(source='secteur.nom', read_only=True, allow_null=True)
    secteur_code = serializers.CharField(source='secteur.code', read_only=True, allow_null=True)
    secteur_couleur = serializers.CharField(source='secteur.couleur', read_only=True, allow_null=True)
    type_prix_code = serializers.CharField(source='type_prix.code', read_only=True, allow_null=True)
    type_prix_libelle = serializers.CharField(source='type_prix.libelle', read_only=True, allow_null=True)
    # Situation RÉELLE du compte (dette antérieure + ventes téléphone/PC + commandes livrées
    # non payées, moins l'avance). « solde » reste le champ saisi (dette antérieure / avance).
    dette_totale = serializers.SerializerMethodField()
    avance = serializers.SerializerMethodField()
    situation_nette = serializers.SerializerMethodField()

    class Meta:
        model = Client
        fields = ('id', 'uuid', 'nom', 'prenom', 'email', 'telephone', 'adresse', 'lat', 'lng',
                  'secteur', 'secteur_nom', 'secteur_code', 'secteur_couleur', 'produits',
                  'nif', 'nis', 'ai', 'rc', 'solde', 'type_prix', 'type_prix_code', 'type_prix_libelle',
                  'dette_totale', 'avance', 'situation_nette')

    def _situation(self, obj):
        """Calculée une seule fois pour toute la liste affichée (4 requêtes au total)."""
        from .comptes_clients import situations_clients
        cache = self.context.setdefault('_situations_clients', {})
        if obj.pk not in cache:
            racine = self.root.instance if self.root is not None else None
            if racine is not None and not isinstance(racine, Client) and hasattr(racine, '__iter__'):
                # Liste de clients : toute la liste d'un coup (ignoré si ce n'est pas une liste de clients)
                ids = [c.pk for c in racine if isinstance(c, Client) and c.pk not in cache] or [obj.pk]
            else:
                ids = [obj.pk]
            cache.update(situations_clients(Client.objects.filter(pk__in=ids)))
        return cache.get(obj.pk) or {}

    def get_dette_totale(self, obj):
        return float(self._situation(obj).get('dette', 0))

    def get_avance(self, obj):
        return float(self._situation(obj).get('avance', 0))

    def get_situation_nette(self, obj):
        """Positif = le client doit de l'argent ; négatif = il a de l'avance."""
        return float(self._situation(obj).get('net', 0))

class AchatSerializer(serializers.ModelSerializer):
    fournisseur_nom = serializers.CharField(source='fournisseur.libelle', read_only=True)
    fournisseur_prenom = serializers.CharField(source='fournisseur.telephone', read_only=True)
    produit_reference = serializers.CharField(source='produit.reference', read_only=True)
    produit_designation = serializers.CharField(source='produit.designation', read_only=True)
    currency_symbol = serializers.CharField(source='produit.currency.symbol', read_only=True)
    warehouse_name = serializers.CharField(source='warehouse.name', read_only=True)
    total_achat = serializers.SerializerMethodField()
    quantite_pieces = serializers.SerializerMethodField()
    prix_unitaire_piece = serializers.SerializerMethodField()
    nb_cartons = serializers.SerializerMethodField()
    prix_carton = serializers.SerializerMethodField()
    unite_achat_display = serializers.CharField(source='get_unite_achat_display', read_only=True)

    class Meta:
        model = Achat
        fields = (
            'id','date_Achat','date_expiration',
            'unite_achat','unite_achat_display','quantite','pieces_par_carton',
            'quantite_pieces','nb_cartons','prix_achat','prix_unitaire_piece','prix_carton',
            'total_achat','currency_symbol',
            'fournisseur','fournisseur_nom','fournisseur_prenom',
            'produit','produit_reference','produit_designation',
            'warehouse','warehouse_name'
        )

    def get_total_achat(self, obj):
        try:
            return obj.get_prix_total()
        except Exception:
            return 0

    def get_quantite_pieces(self, obj):
        try:
            return obj.get_quantite_pieces()
        except Exception:
            return obj.quantite

    def get_prix_unitaire_piece(self, obj):
        try:
            return obj.get_prix_unitaire_piece()
        except Exception:
            return obj.prix_achat

    def get_nb_cartons(self, obj):
        try:
            return obj.get_nb_cartons()
        except Exception:
            return None

    def get_prix_carton(self, obj):
        try:
            return obj.get_prix_carton()
        except Exception:
            return None

    def validate(self, attrs):
        """Coherence de la saisie en cartons : pieces_par_carton >= 1 et quantite (en
        pieces) multiple de pieces_par_carton."""
        unite = attrs.get('unite_achat', getattr(self.instance, 'unite_achat', 'piece'))
        if unite == 'carton':
            ppc = attrs.get('pieces_par_carton', getattr(self.instance, 'pieces_par_carton', 1))
            qte = attrs.get('quantite', getattr(self.instance, 'quantite', 0))
            if not ppc or ppc <= 0:
                raise serializers.ValidationError({'pieces_par_carton': "Indiquez le nombre de pièces par carton (au moins 1)."})
            if qte is not None and qte % ppc != 0:
                raise serializers.ValidationError({
                    'quantite': f"La quantité ({qte} pièces) doit être un multiple de {ppc} pièces par carton."
                })
        return attrs

class LigneLivraisonSerializer(serializers.ModelSerializer):
    class Meta:
        model = LigneLivraison
        fields = ('id', 'produit', 'quantite', 'prixU_snapshot')

class BonLivraisonSerializer(serializers.ModelSerializer):
    lignes = LigneLivraisonSerializer(many=True)
    has_facture = serializers.SerializerMethodField()
    client_nom = serializers.CharField(source='client.nom', read_only=True, allow_null=True)
    client_prenom = serializers.CharField(source='client.prenom', read_only=True, allow_null=True)
    vente_numero = serializers.SerializerMethodField()

    class Meta:
        model = BonLivraison
        fields = ('id', 'numero', 'date_creation', 'client', 'client_nom', 'client_prenom', 'statut', 'observations', 'lignes', 'has_facture', 'vente_numero')
        extra_kwargs = {
            'numero': {'required': False}
        }

    def get_vente_numero(self, obj):
        vente = obj.ventes.order_by('-date_vente').first()
        return vente.numero if vente else None

    def get_has_facture(self, obj):
        return obj.factures.filter(statut__in=['draft', 'issued', 'paid']).exists()

    def create(self, validated_data):
        lignes_data = validated_data.pop('lignes', [])
        numero = validated_data.get('numero')
        if not numero:
            base = 'BL-'
            n = BonLivraison.objects.count() + 1
            # ensure unique number
            while True:
                candidate = f"{base}{n:05d}"
                if not BonLivraison.objects.filter(numero=candidate).exists():
                    numero = candidate
                    break
                n += 1
            validated_data['numero'] = numero
        bon = BonLivraison.objects.create(**validated_data)
        for ld in lignes_data:
            LigneLivraison.objects.create(bon=bon, **ld)
        return bon

    def update(self, instance, validated_data):
        lignes_data = validated_data.pop('lignes', None)
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()
        if lignes_data is not None:
            instance.lignes.all().delete()
            for ld in lignes_data:
                LigneLivraison.objects.create(bon=instance, **ld)
        return instance

class LigneFactureSerializer(serializers.ModelSerializer):
    class Meta:
        model = LigneFacture
        fields = ('id', 'produit', 'designation', 'quantite', 'prixU_snapshot')

class FactureSerializer(serializers.ModelSerializer):
    lignes = LigneFactureSerializer(many=True)
    client_nom = serializers.CharField(source='client.nom', read_only=True)
    client_prenom = serializers.CharField(source='client.prenom', read_only=True)

    class Meta:
        model = Facture
        fields = (
            'id', 'numero', 'date_emission', 'client', 'client_nom', 'client_prenom',
            'bon_livraison', 'statut', 'tva_rate', 'total_ht', 'total_tva', 'total_ttc', 'lignes'
        )
        read_only_fields = ('total_ht', 'total_tva', 'total_ttc', 'client_nom', 'client_prenom')

    def to_representation(self, instance):
        """Convertir datetime en date pour éviter l'erreur de sérialisation"""
        ret = super().to_representation(instance)
        # Convertir date_emission de datetime à date si nécessaire
        if 'date_emission' in ret and ret['date_emission']:
            # Si c'est un datetime string avec heure, on extrait juste la date
            if isinstance(ret['date_emission'], str) and 'T' in ret['date_emission']:
                ret['date_emission'] = ret['date_emission'].split('T')[0]
        return ret

    def create(self, validated_data):
        lignes_data = validated_data.pop('lignes', [])
        facture = Facture.objects.create(**validated_data)
        for ld in lignes_data:
            # default designation from produit if missing
            if not ld.get('designation'):
                p = Produit.objects.get(pk=ld['produit'].id)
                ld['designation'] = p.designation
            LigneFacture.objects.create(facture=facture, **ld)
        facture.recompute_totals()
        facture.save(update_fields=['total_ht', 'total_tva', 'total_ttc'])
        return facture

    def update(self, instance, validated_data):
        lignes_data = validated_data.pop('lignes', None)
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()
        if lignes_data is not None:
            instance.lignes.all().delete()
            for ld in lignes_data:
                if not ld.get('designation'):
                    p = Produit.objects.get(pk=ld['produit'].id)
                    ld['designation'] = p.designation
                LigneFacture.objects.create(facture=instance, **ld)
        instance.recompute_totals()
        instance.save(update_fields=['total_ht', 'total_tva', 'total_ttc'])
        return instance

class WarehouseSerializer(serializers.ModelSerializer):
    stocks_count = serializers.SerializerMethodField()
    stocks_total = serializers.SerializerMethodField()

    class Meta:
        model = Warehouse
        fields = ('id', 'name', 'code', 'is_active', 'stocks_count', 'stocks_total')

    def get_stocks_count(self, obj):
        try:
            return obj.stocks.count()
        except Exception:
            return 0

    def get_stocks_total(self, obj):
        try:
            from django.db.models import Sum
            return obj.stocks.aggregate(total=Sum('quantity')).get('total') or 0
        except Exception:
            return 0

class ProductStockSerializer(serializers.ModelSerializer):
    produit_reference = serializers.CharField(source='produit.reference', read_only=True)
    produit_designation = serializers.CharField(source='produit.designation', read_only=True)
    warehouse_code = serializers.CharField(source='warehouse.code', read_only=True)
    warehouse_name = serializers.CharField(source='warehouse.name', read_only=True)
    # Pour l'onglet « Stock par entrepôt » : valeur, état du stock et Colisage
    prix_unitaire = serializers.DecimalField(source='produit.prixU', max_digits=12, decimal_places=2, read_only=True)
    seuil_alerte = serializers.IntegerField(source='produit.seuil_alerte', read_only=True)
    seuil_critique = serializers.IntegerField(source='produit.seuil_critique', read_only=True)
    unites_par_carton = serializers.SerializerMethodField()

    def get_unites_par_carton(self, obj):
        return obj.produit.get_unites_par_carton()

    class Meta:
        model = ProductStock
        fields = ('id', 'produit', 'produit_reference', 'produit_designation', 'warehouse', 'warehouse_code',
                  'warehouse_name', 'quantity', 'prix_unitaire', 'seuil_alerte', 'seuil_critique', 'unites_par_carton')

class StockMoveSerializer(serializers.ModelSerializer):
    produit_reference = serializers.CharField(source='produit.reference', read_only=True)
    produit_designation = serializers.CharField(source='produit.designation', read_only=True)
    warehouse_code = serializers.CharField(source='warehouse.code', read_only=True)
    warehouse_name = serializers.CharField(source='warehouse.name', read_only=True)
    source_display = serializers.CharField(source='get_source_display', read_only=True)
    class Meta:
        model = StockMove
        fields = ('id', 'produit', 'produit_reference', 'produit_designation', 'warehouse', 'warehouse_code', 'warehouse_name', 'delta', 'source', 'source_display', 'ref_id', 'date', 'note')

class InventoryLineSerializer(serializers.ModelSerializer):
    produit_reference = serializers.CharField(source='produit.reference', read_only=True)
    produit_designation = serializers.CharField(source='produit.designation', read_only=True)
    produit_code_barre = serializers.CharField(source='produit.code_barre', read_only=True)
    # Attendu par l'ecran de details (la colonne Categorie affichait toujours N/A)
    produit_categorie = serializers.CharField(source='produit.categorie.nom', read_only=True, default=None)
    variance = serializers.SerializerMethodField()
    is_completed = serializers.SerializerMethodField()
    counted_by_username = serializers.SerializerMethodField()

    class Meta:
        model = InventoryLine
        fields = ('id', 'produit', 'produit_reference', 'produit_designation',
                 'produit_code_barre', 'produit_categorie',
                 'counted_qty', 'snapshot_qty', 'variance', 'is_completed',
                 'counted_by', 'counted_by_username', 'counted_at')

    def get_variance(self, obj):
        try:
            return obj.get_variance() if hasattr(obj, 'get_variance') else None
        except Exception:
            return None

    def get_is_completed(self, obj):
        # Une ligne est terminee quand une quantite comptee est saisie (0 compris).
        # (Avant : appel d'une methode is_completed() inexistante -> toujours False.)
        return obj.counted_qty is not None

    def get_counted_by_username(self, obj):
        try:
            return obj.counted_by.username if obj.counted_by else None
        except Exception:
            return None

class InventorySessionSerializer(serializers.ModelSerializer):
    lignes = InventoryLineSerializer(many=True, required=False)
    created_by_username = serializers.SerializerMethodField()
    validated_by_username = serializers.SerializerMethodField()
    statut_display = serializers.CharField(source='get_statut_display', read_only=True, required=False)
    can_be_validated = serializers.SerializerMethodField()
    missing_products_count = serializers.SerializerMethodField()
    warehouse_name = serializers.CharField(source='warehouse.name', read_only=True, default=None)

    class Meta:
        model = InventorySession
        fields = ('id', 'numero', 'date', 'statut', 'statut_display', 'note', 'warehouse', 'warehouse_name',
                 'created_by', 'created_by_username', 'validated_by', 'validated_by_username',
                 'total_products', 'completed_products', 'completion_percentage',
                 'can_be_validated', 'missing_products_count', 'lignes')
        # numéro généré automatiquement (INV-<année>-NNNN) s'il est absent
        extra_kwargs = {'numero': {'required': False, 'allow_blank': True}}

    def get_created_by_username(self, obj):
        try:
            return obj.created_by.username if obj.created_by else None
        except Exception:
            return None

    def get_validated_by_username(self, obj):
        try:
            return obj.validated_by.username if obj.validated_by else None
        except Exception:
            return None

    def get_missing_products_count(self, obj):
        try:
            return obj.get_missing_products().count() if hasattr(obj, 'get_missing_products') else 0
        except Exception:
            return 0

    def get_can_be_validated(self, obj):
        try:
            return obj.can_be_validated() if hasattr(obj, 'can_be_validated') else False
        except Exception:
            return False

    def create(self, validated_data):
        lignes_data = validated_data.pop('lignes', [])
        session = InventorySession.objects.create(**validated_data)
        for ld in lignes_data:
            InventoryLine.objects.create(session=session, **ld)
        return session

    def update(self, instance, validated_data):
        lignes_data = validated_data.pop('lignes', None)
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()
        if lignes_data is not None:
            instance.lignes.all().delete()
            for ld in lignes_data:
                InventoryLine.objects.create(session=instance, **ld)
        return instance

# Serializers pour les Ventes
class LigneVenteSerializer(serializers.ModelSerializer):
    produit_nom = serializers.CharField(source='produit.designation', read_only=True)
    produit_reference = serializers.CharField(source='produit.reference', read_only=True)
    produit_stock_actuel = serializers.IntegerField(source='produit.quantite', read_only=True)
    currency_code = serializers.CharField(source='currency.code', read_only=True)
    currency_symbol = serializers.CharField(source='currency.symbol', read_only=True)
    total_ligne = serializers.SerializerMethodField()
    total_ligne_vente_currency = serializers.SerializerMethodField()
    prix_formatted = serializers.SerializerMethodField()

    # Champs promotion
    promotion_code = serializers.CharField(source='promotion.code', read_only=True)
    promotion_nom = serializers.CharField(source='promotion.nom', read_only=True)
    a_promotion = serializers.SerializerMethodField()
    economie_totale = serializers.SerializerMethodField()
    # Unités par carton du produit (1 = pas de conditionnement carton)
    produit_unites_par_carton = serializers.SerializerMethodField()

    class Meta:
        model = LigneVente
        fields = ['id', 'produit', 'produit_nom', 'produit_reference', 'produit_stock_actuel',
                 'produit_unites_par_carton',
                 'designation', 'quantite', 'prixU_snapshot', 'currency', 'currency_code',
                 'currency_symbol', 'prix_formatted', 'total_ligne', 'total_ligne_vente_currency',
                 'promotion', 'promotion_code', 'promotion_nom', 'prix_original', 'remise_promo',
                 'quantite_offerte', 'a_promotion', 'economie_totale']

    def get_a_promotion(self, obj):
        return obj.promotion is not None

    def get_produit_unites_par_carton(self, obj):
        return obj.produit.get_unites_par_carton() if obj.produit_id else 1

    def get_economie_totale(self, obj):
        if obj.prix_original and obj.prixU_snapshot:
            return float((obj.prix_original - obj.prixU_snapshot) * obj.quantite)
        return 0
    
    def get_total_ligne(self, obj):
        return obj.quantite * obj.prixU_snapshot
    
    def get_total_ligne_vente_currency(self, obj):
        return obj.get_total_in_sale_currency()
    
    def get_prix_formatted(self, obj):
        currency = obj.currency or obj.vente.get_sale_currency()
        symbol = currency.symbol if currency else 'DA'
        return f"{obj.prixU_snapshot} {symbol}"

class PaiementVenteSerializer(serializers.ModelSerializer):
    moyen_paiement_display = serializers.CharField(source='get_moyen_paiement_display', read_only=True)
    created_by_username = serializers.CharField(source='created_by.username', read_only=True)

    class Meta:
        model = PaiementVente
        fields = ['id', 'vente', 'date_paiement', 'montant', 'moyen_paiement',
                 'moyen_paiement_display', 'reference', 'notes', 'created_by',
                 'created_by_username', 'created_at']
        read_only_fields = ['created_by', 'created_at']

class VenteSerializer(serializers.ModelSerializer):
    lignes = LigneVenteSerializer(many=True, read_only=True)
    paiements = PaiementVenteSerializer(many=True, read_only=True)
    client_nom = serializers.CharField(source='client.nom', read_only=True)
    client_prenom = serializers.CharField(source='client.prenom', read_only=True)
    statut_display = serializers.CharField(source='get_statut_display', read_only=True)
    type_paiement_display = serializers.CharField(source='get_type_paiement_display', read_only=True)
    currency_code = serializers.CharField(source='currency.code', read_only=True)
    currency_symbol = serializers.CharField(source='currency.symbol', read_only=True)
    warehouse_code = serializers.CharField(source='warehouse.code', read_only=True)
    warehouse_name = serializers.CharField(source='warehouse.name', read_only=True)
    nombre_articles = serializers.SerializerMethodField()
    total_formatted = serializers.SerializerMethodField()
    montant_paye = serializers.SerializerMethodField()
    reste_a_payer = serializers.SerializerMethodField()
    is_paye = serializers.SerializerMethodField()

    class Meta:
        model = Vente
        fields = ['id', 'numero', 'date_vente', 'client', 'client_nom', 'client_prenom',
                 'type_paiement', 'type_paiement_display', 'statut', 'statut_display',
                 'warehouse', 'warehouse_code', 'warehouse_name',
                 'currency', 'currency_code', 'currency_symbol', 'exchange_rate_snapshot',
                 'total_ht', 'total_ttc', 'total_formatted', 'remise_percent', 'observations',
                 'bon_livraison', 'facture', 'lignes', 'paiements', 'nombre_articles',
                 'montant_paye', 'reste_a_payer', 'is_paye']
        read_only_fields = ['total_ht', 'total_ttc']
    
    def get_nombre_articles(self, obj):
        return obj.lignes.count()

    def get_total_formatted(self, obj):
        currency = obj.get_sale_currency()
        symbol = currency.symbol if currency else 'DA'
        return f"{obj.total_ttc} {symbol}"

    def get_montant_paye(self, obj):
        return float(obj.get_montant_paye())

    def get_reste_a_payer(self, obj):
        return float(obj.get_reste_a_payer())

    def get_is_paye(self, obj):
        return obj.is_paye()

class VenteCreateSerializer(serializers.ModelSerializer):
    lignes = LigneVenteSerializer(many=True)

    class Meta:
        model = Vente
        fields = ['numero', 'client', 'type_paiement', 'statut', 'warehouse', 'currency', 'remise_percent', 'observations', 'lignes']
        extra_kwargs = {
            'numero': {'required': False},
            'statut': {'required': False}
        }
    
    def create(self, validated_data):
        from django.db import transaction
        lignes_data = validated_data.pop('lignes')

        # Générer un numéro automatique si pas fourni
        if not validated_data.get('numero'):
            base = 'VTE-'
            n = Vente.objects.count() + 1
            while True:
                candidate = f"{base}{n:05d}"
                if not Vente.objects.filter(numero=candidate).exists():
                    validated_data['numero'] = candidate
                    break
                n += 1

        # Exiger un entrepôt: utiliser par défaut si non fourni
        from .models import SystemConfig, Warehouse, ProductStock
        req = self.context.get('request')
        cfg_company = validated_data.get('company') or (
            (getattr(req, 'company', None) or SystemConfig.company_of_user(getattr(req, 'user', None))) if req else None)
        wh = validated_data.get('warehouse')
        if not wh or (hasattr(wh, 'is_active') and not wh.is_active):
            wh = SystemConfig.ensure_default_warehouse(cfg_company)
            validated_data['warehouse'] = wh

        # Définir la devise par défaut si pas spécifiée
        if not validated_data.get('currency'):
            validated_data['currency'] = Currency.get_default(cfg_company)

        # Définir le statut par défaut à 'draft' si pas spécifié
        if 'statut' not in validated_data:
            validated_data['statut'] = 'draft'

        # Pré-vérifier le stock disponible pour chaque ligne SEULEMENT si la vente est completed
        if validated_data.get('statut') == 'completed':
            insuffisants = []
            for ld in lignes_data:
                produit = ld['produit']
                qty = int(ld.get('quantite') or 0)
                if qty <= 0:
                    continue
                qty += LigneVente.offerts_en_plus(ld.get('promotion'), qty)   # articles offerts en plus
                if produit.quantite < qty:
                    insuffisants.append({'produit': produit.id, 'reference': produit.reference, 'stock': produit.quantite, 'demande': qty})
            if insuffisants:
                raise serializers.ValidationError({'detail': 'Stock insuffisant', 'lignes': insuffisants})

            # Promotions : « Usage max » / « Usage par client » atteints -> la promo ne s'applique plus
            client_vente = validated_data.get('client')
            vues = set()
            for ld in lignes_data:
                promo = ld.get('promotion')
                if promo is None or promo.pk in vues:
                    continue
                vues.add(promo.pk)
                if promo.usage_epuise(client_vente):
                    raise serializers.ValidationError({'detail': promo.message_usage_epuise(client_vente),
                                                       'promotion': promo.pk})

        with transaction.atomic():
            vente = Vente.objects.create(**validated_data)

            for ligne_data in lignes_data:
                produit = ligne_data['produit']
                qty = int(ligne_data.get('quantite') or 0)

                # Utiliser le prix configuré dans PrixProduit si pas spécifié
                if 'prixU_snapshot' not in ligne_data:
                    prix_final = produit.prixU  # Fallback par défaut

                    # Essayer de récupérer le prix du CodePrix par défaut
                    client = vente.client
                    type_prix_client = client.type_prix if client else None

                    # Récupérer le CodePrix par défaut ou actif (de l'entreprise de la vente)
                    code_prix_defaut = CodePrix.get_default(
                        getattr(vente, 'company', None) or getattr(client, 'company', None) or produit.company)

                    if code_prix_defaut and type_prix_client:
                        # Chercher le prix configuré pour ce produit/code_prix/type_prix
                        prix_produit = PrixProduit.objects.filter(
                            produit=produit,
                            code_prix=code_prix_defaut,
                            type_prix=type_prix_client,
                            is_active=True
                        ).first()

                        if prix_produit:
                            prix_final = prix_produit.prix

                    ligne_data['prixU_snapshot'] = prix_final

                # Utiliser le nom du produit si designation pas spécifiée
                if 'designation' not in ligne_data:
                    ligne_data['designation'] = produit.designation

                # Définir la devise de la ligne (héritée du produit)
                if 'currency' not in ligne_data:
                    ligne_data['currency'] = produit.currency or vente.get_sale_currency()

                # Offre « Y offert(s) » : quantité offerte recalculée par le serveur ; elle sort du stock
                offerts = LigneVente.offerts_en_plus(ligne_data.get('promotion'), qty)
                if offerts:
                    ligne_data['quantite_offerte'] = offerts
                LigneVente.objects.create(vente=vente, **ligne_data)
                qty += offerts

                # Décrémenter le stock SEULEMENT si la vente est finalisée (completed)
                if qty > 0 and vente.statut == 'completed':
                    # décrément agrégé (back-compat)
                    produit.quantite = produit.quantite - qty
                    produit.save(update_fields=['quantite'])
                    # décrément par entrepôt
                    ps, _ = ProductStock.objects.get_or_create(produit=produit, warehouse=vente.warehouse, defaults={'quantity': 0})
                    ps.quantity = max(0, (ps.quantity or 0) - qty)
                    ps.save(update_fields=['quantity'])
                    # mouvement de sortie rattaché à l'entrepôt
                    StockMove.objects.create(produit=produit, warehouse=vente.warehouse, delta=-(qty), source='VENTE', ref_id=str(vente.id), note=f"Vente {vente.numero}")

            vente.recompute_totals()
            vente.save()
            # Vente créée directement validée (hors crédit) : payée à la validation
            req = self.context.get('request') if hasattr(self, 'context') else None
            vente.enregistrer_paiement_validation(getattr(req, 'user', None) if req and req.user.is_authenticated else None)
            # Vente finalisée : compteur d'utilisation des promotions (une fois par vente)
            vente.enregistrer_usage_promotions()
            return vente
    
    def update(self, instance, validated_data):
        lignes_data = validated_data.pop('lignes', None)
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()
        
        if lignes_data is not None:
            instance.lignes.all().delete()
            for ligne_data in lignes_data:
                produit = ligne_data['produit']

                # Utiliser le prix configuré dans PrixProduit si pas spécifié
                if 'prixU_snapshot' not in ligne_data:
                    prix_final = produit.prixU  # Fallback par défaut

                    # Essayer de récupérer le prix du CodePrix par défaut
                    client = instance.client
                    type_prix_client = client.type_prix if client else None

                    # Récupérer le CodePrix par défaut ou actif (de l'entreprise de la vente)
                    code_prix_defaut = CodePrix.get_default(
                        getattr(instance, 'company', None) or getattr(client, 'company', None) or produit.company)

                    if code_prix_defaut and type_prix_client:
                        # Chercher le prix configuré pour ce produit/code_prix/type_prix
                        prix_produit = PrixProduit.objects.filter(
                            produit=produit,
                            code_prix=code_prix_defaut,
                            type_prix=type_prix_client,
                            is_active=True
                        ).first()

                        if prix_produit:
                            prix_final = prix_produit.prix

                    ligne_data['prixU_snapshot'] = prix_final

                if 'designation' not in ligne_data:
                    ligne_data['designation'] = produit.designation
                LigneVente.objects.create(vente=instance, **ligne_data)

        instance.recompute_totals()
        instance.save()
        return instance


# ==========================================
# SERIALIZERS MODULE DE DISTRIBUTION
# ==========================================

class LivreurSerializer(serializers.ModelSerializer):
    """Serializer pour le modèle Livreur"""
    full_name = serializers.SerializerMethodField()
    nombre_tournees = serializers.SerializerMethodField()
    tournees_en_cours = serializers.SerializerMethodField()

    class Meta:
        model = Livreur
        fields = [
            'id', 'nom', 'prenom', 'full_name', 'telephone', 'email', 'adresse',
            'vehicule_type', 'vehicule_marque', 'immatriculation', 'capacite_charge',
            'numero_permis', 'date_expiration_permis',
            'is_active', 'is_disponible',
            'nombre_tournees', 'tournees_en_cours',
            'created_at', 'updated_at'
        ]
        read_only_fields = ['created_at', 'updated_at']

    def get_full_name(self, obj):
        return obj.get_full_name()

    def get_nombre_tournees(self, obj):
        """Retourne le nombre total de tournées effectuées"""
        return obj.tournees.filter(statut__in=['terminee', 'en_cours']).count()

    def get_tournees_en_cours(self, obj):
        """Retourne le nombre de tournées en cours"""
        return obj.tournees.filter(statut='en_cours').count()


class ArretLivraisonSerializer(serializers.ModelSerializer):
    """Serializer pour le modèle ArretLivraison"""
    client_nom = serializers.CharField(source='client.nom', read_only=True)
    client_telephone = serializers.CharField(source='client.telephone', read_only=True)
    statut_display = serializers.CharField(source='get_statut_display', read_only=True)
    duree_arret = serializers.SerializerMethodField()
    bon_livraison_numero = serializers.CharField(source='bon_livraison.numero', read_only=True, allow_null=True)
    vente_numero = serializers.CharField(source='vente.numero', read_only=True, allow_null=True)

    class Meta:
        model = ArretLivraison
        fields = [
            'id', 'tournee', 'bon_livraison', 'bon_livraison_numero',
            'vente', 'vente_numero', 'client', 'client_nom', 'client_telephone',
            'ordre', 'heure_prevue', 'heure_arrivee', 'heure_depart',
            'adresse_livraison', 'statut', 'statut_display',
            'signature_client', 'nom_recepteur',
            'commentaire', 'raison_echec', 'photo_livraison',
            'duree_arret', 'created_at', 'updated_at'
        ]
        read_only_fields = ['created_at', 'updated_at']

    def get_duree_arret(self, obj):
        return obj.get_duree_arret()


class TourneeSerializer(serializers.ModelSerializer):
    """Serializer pour le modèle Tournee"""
    livreur_nom = serializers.SerializerMethodField()
    warehouse_nom = serializers.CharField(source='warehouse.name', read_only=True, allow_null=True)
    statut_display = serializers.CharField(source='get_statut_display', read_only=True)
    code_prix_libelle = serializers.CharField(source='code_prix.libelle', read_only=True, allow_null=True)
    code_prix_code = serializers.CharField(source='code_prix.code', read_only=True, allow_null=True)
    nombre_arrets = serializers.SerializerMethodField()
    arrets_livres = serializers.SerializerMethodField()
    taux_reussite = serializers.SerializerMethodField()
    arrets = ArretLivraisonSerializer(many=True, read_only=True)

    class Meta:
        model = Tournee
        fields = [
            'id', 'numero', 'date', 'livreur', 'livreur_nom',
            'warehouse', 'warehouse_nom',
            'heure_depart_prevue', 'heure_depart_reelle',
            'heure_retour_prevue', 'heure_retour_reelle',
            'statut', 'statut_display',
            'code_prix', 'code_prix_libelle', 'code_prix_code',
            'distance_km', 'commentaire',
            'nombre_arrets', 'arrets_livres', 'taux_reussite',
            'arrets', 'created_at', 'updated_at'
        ]
        read_only_fields = ['numero', 'created_at', 'updated_at']

    def get_livreur_nom(self, obj):
        if obj.livreur:
            return obj.livreur.get_full_name()
        return None

    def get_nombre_arrets(self, obj):
        return obj.get_nombre_arrets()

    def get_arrets_livres(self, obj):
        return obj.get_arrets_livres()

    def get_taux_reussite(self, obj):
        return obj.get_taux_reussite()

    def create(self, validated_data):
        """Générer automatiquement le numéro de tournée"""
        from datetime import datetime

        # Générer le numéro automatiquement
        date = validated_data.get('date', datetime.now().date())
        date_str = date.strftime('%Y%m%d')

        # Trouver le dernier numéro de tournée du jour
        from API.models import Tournee
        last_tournee = Tournee.objects.filter(
            numero__startswith=f'TOUR-{date_str}'
        ).order_by('-numero').first()

        if last_tournee:
            # Extraire le compteur et incrémenter
            last_counter = int(last_tournee.numero.split('-')[-1])
            counter = last_counter + 1
        else:
            counter = 1

        # Générer le numéro
        numero = f'TOUR-{date_str}-{counter:03d}'
        validated_data['numero'] = numero

        return super().create(validated_data)


class TourneeListSerializer(serializers.ModelSerializer):
    """Serializer simplifié pour la liste des tournées (sans les arrêts)"""
    livreur_nom = serializers.SerializerMethodField()
    warehouse_nom = serializers.CharField(source='warehouse.name', read_only=True, allow_null=True)
    statut_display = serializers.CharField(source='get_statut_display', read_only=True)
    code_prix_libelle = serializers.CharField(source='code_prix.libelle', read_only=True, allow_null=True)
    code_prix_code = serializers.CharField(source='code_prix.code', read_only=True, allow_null=True)
    nombre_arrets = serializers.SerializerMethodField()
    arrets_livres = serializers.SerializerMethodField()
    taux_reussite = serializers.SerializerMethodField()

    class Meta:
        model = Tournee
        fields = [
            'id', 'numero', 'date', 'livreur', 'livreur_nom',
            'warehouse', 'warehouse_nom',
            'heure_depart_prevue', 'heure_depart_reelle',
            'heure_retour_prevue', 'heure_retour_reelle',
            'statut', 'statut_display',
            'code_prix', 'code_prix_libelle', 'code_prix_code',
            'distance_km',
            'nombre_arrets', 'arrets_livres', 'taux_reussite',
            'created_at'
        ]

    def get_livreur_nom(self, obj):
        if obj.livreur:
            return obj.livreur.get_full_name()
        return None

    def get_nombre_arrets(self, obj):
        return obj.get_nombre_arrets()

    def get_arrets_livres(self, obj):
        return obj.get_arrets_livres()

    def get_taux_reussite(self, obj):
        return obj.get_taux_reussite()


# ==========================================
# SERIALIZERS VISITES CLIENTS
# ==========================================

class VisiteClientSerializer(serializers.ModelSerializer):
    """Serializer pour les visites clients"""
    client_nom = serializers.CharField(source='client.nom', read_only=True)
    client_adresse = serializers.CharField(source='client.adresse', read_only=True)
    livreur_nom = serializers.CharField(source='livreur.nom', read_only=True)
    resultat_display = serializers.CharField(source='get_resultat_display', read_only=True)

    class Meta:
        from .distribution_models import VisiteClient
        model = VisiteClient
        fields = [
            'id', 'client', 'client_nom', 'client_adresse', 'livreur', 'livreur_nom', 'tournee',
            'date_visite', 'heure_visite', 'latitude', 'longitude',
            'resultat', 'resultat_display', 'notes', 'app_id',
            'created_at', 'updated_at'
        ]
        read_only_fields = ['created_at', 'updated_at']

    def create(self, validated_data):
        from .distribution_models import VisiteClient
        # Assigner la company depuis le client si pas fournie
        if 'company' not in validated_data and validated_data.get('client'):
            validated_data['company'] = validated_data['client'].company
        return VisiteClient.objects.create(**validated_data)


# ==========================================
# SERIALIZERS CONDITIONNEMENT
# ==========================================

class ConditionnementSerializer(serializers.ModelSerializer):
    """Serializer pour le conditionnement des produits"""
    produit_reference = serializers.CharField(source='produit.reference', read_only=True)
    produit_designation = serializers.CharField(source='produit.designation', read_only=True)
    produit_prix_unitaire = serializers.DecimalField(
        source='produit.prixU', max_digits=10, decimal_places=2, read_only=True
    )
    prix_carton_calcule = serializers.SerializerMethodField()
    prix_colis_calcule = serializers.SerializerMethodField()
    unites_par_colis = serializers.SerializerMethodField()
    unites_par_palette = serializers.SerializerMethodField()

    class Meta:
        model = Conditionnement
        fields = [
            'id', 'produit', 'produit_reference', 'produit_designation', 'produit_prix_unitaire',
            'unites_par_carton', 'prix_carton', 'prix_carton_calcule',
            'cartons_par_colis', 'prix_colis', 'prix_colis_calcule', 'unites_par_colis',
            'colis_par_palette', 'prix_palette', 'unites_par_palette',
            'prix_demunerisation',
            'poids_carton', 'dimensions_carton',
            'is_active', 'created_at', 'updated_at'
        ]
        read_only_fields = ['created_at', 'updated_at']

    def get_prix_carton_calcule(self, obj):
        return obj.get_prix_carton_calcule()

    def get_prix_colis_calcule(self, obj):
        return obj.get_prix_colis_calcule()

    def get_unites_par_colis(self, obj):
        return obj.get_unites_par_colis()

    def get_unites_par_palette(self, obj):
        return obj.get_unites_par_palette()


# ==========================================
# SERIALIZERS PROMOTIONS
# ==========================================

class PromotionSerializer(serializers.ModelSerializer):
    """Serializer complet pour les promotions"""
    produit_reference = serializers.CharField(source='produit.reference', read_only=True, allow_null=True)
    produit_designation = serializers.CharField(source='produit.designation', read_only=True, allow_null=True)
    produit_prix = serializers.DecimalField(
        source='produit.prixU', max_digits=10, decimal_places=2, read_only=True, allow_null=True
    )
    categorie_nom = serializers.CharField(source='categorie.nom', read_only=True, allow_null=True)
    currency_code = serializers.CharField(source='currency.code', read_only=True, allow_null=True)
    currency_symbol = serializers.CharField(source='currency.symbol', read_only=True, allow_null=True)
    code_prix_code = serializers.CharField(source='code_prix.code', read_only=True, allow_null=True)
    code_prix_libelle = serializers.CharField(source='code_prix.libelle', read_only=True, allow_null=True)
    type_promotion_display = serializers.CharField(source='get_type_promotion_display', read_only=True)
    unite_application_display = serializers.CharField(source='get_unite_application_display', read_only=True)
    conditionnement_minimum_display = serializers.CharField(source='get_conditionnement_minimum_display', read_only=True)
    statut_display = serializers.CharField(source='get_statut_display', read_only=True)
    created_by_username = serializers.CharField(source='created_by.username', read_only=True, allow_null=True)
    types_prix_eligibles_list = serializers.SerializerMethodField()
    is_valid = serializers.SerializerMethodField()
    usage_restant = serializers.SerializerMethodField()
    jours_restants = serializers.SerializerMethodField()

    class Meta:
        model = Promotion
        fields = [
            'id', 'code', 'nom', 'description',
            'type_promotion', 'type_promotion_display',
            'valeur_pourcentage', 'valeur_fixe', 'prix_special',
            'quantite_achat', 'quantite_offerte',
            'unite_application', 'unite_application_display',
            'currency', 'currency_code', 'currency_symbol',
            'code_prix', 'code_prix_code', 'code_prix_libelle',
            'produit', 'produit_reference', 'produit_designation', 'produit_prix',
            'categorie', 'categorie_nom',
            'date_debut', 'date_fin', 'jours_restants',
            'quantite_minimum', 'quantite_maximum',
            'conditionnement_minimum', 'conditionnement_minimum_display',
            'carton_complet_requis',
            'est_cumulable', 'priorite',
            'usage_maximum', 'usage_par_client', 'usage_actuel', 'usage_restant',
            'types_prix_eligibles', 'types_prix_eligibles_list',
            'statut', 'statut_display', 'is_valid',
            'created_by', 'created_by_username',
            'created_at', 'updated_at'
        ]
        read_only_fields = ['usage_actuel', 'created_at', 'updated_at']

    def get_types_prix_eligibles_list(self, obj):
        return [{'id': tp.id, 'code': tp.code, 'libelle': tp.libelle}
                for tp in obj.types_prix_eligibles.all()]

    def get_is_valid(self, obj):
        return obj.is_valid()

    def get_usage_restant(self, obj):
        if obj.usage_maximum:
            return max(0, obj.usage_maximum - obj.usage_actuel)
        return None

    def get_jours_restants(self, obj):
        from django.utils import timezone
        now = timezone.now()
        if obj.date_fin > now:
            delta = obj.date_fin - now
            return delta.days
        return 0

    def validate(self, data):
        """Validation personnalisée pour les promotions"""
        type_promo = data.get('type_promotion')

        # Validation selon le type de promotion
        if type_promo == 'pourcentage':
            if not data.get('valeur_pourcentage'):
                raise serializers.ValidationError({
                    'valeur_pourcentage': 'Le pourcentage est requis pour ce type de promotion.'
                })
            if data.get('valeur_pourcentage', 0) <= 0 or data.get('valeur_pourcentage', 0) > 100:
                raise serializers.ValidationError({
                    'valeur_pourcentage': 'Le pourcentage doit être entre 0 et 100.'
                })

        elif type_promo == 'valeur_fixe':
            if not data.get('valeur_fixe'):
                raise serializers.ValidationError({
                    'valeur_fixe': 'La valeur fixe est requise pour ce type de promotion.'
                })

        elif type_promo == 'prix_special':
            if not data.get('prix_special'):
                raise serializers.ValidationError({
                    'prix_special': 'Le prix spécial est requis pour ce type de promotion.'
                })

        elif type_promo in ['achetez_x_payez_y', 'achetez_x_offert_y']:
            if not data.get('quantite_achat'):
                raise serializers.ValidationError({
                    'quantite_achat': 'La quantité à acheter est requise pour ce type de promotion.'
                })
            if not data.get('quantite_offerte'):
                raise serializers.ValidationError({
                    'quantite_offerte': 'La quantité offerte/payée est requise pour ce type de promotion.'
                })

        # Vérifier qu'au moins un produit ou une catégorie est sélectionné
        if not data.get('produit') and not data.get('categorie'):
            raise serializers.ValidationError({
                'produit': 'Veuillez sélectionner un produit ou une catégorie.',
                'categorie': 'Veuillez sélectionner un produit ou une catégorie.'
            })

        # Vérifier les dates
        date_debut = data.get('date_debut')
        date_fin = data.get('date_fin')
        if date_debut and date_fin and date_fin <= date_debut:
            raise serializers.ValidationError({
                'date_fin': 'La date de fin doit être postérieure à la date de début.'
            })

        return data

    def create(self, validated_data):
        types_prix = validated_data.pop('types_prix_eligibles', [])
        promotion = Promotion.objects.create(**validated_data)
        if types_prix:
            promotion.types_prix_eligibles.set(types_prix)
        return promotion

    def update(self, instance, validated_data):
        types_prix = validated_data.pop('types_prix_eligibles', None)
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()
        if types_prix is not None:
            instance.types_prix_eligibles.set(types_prix)
        return instance


class PromotionListSerializer(serializers.ModelSerializer):
    """Serializer simplifié pour la liste des promotions"""
    produit_designation = serializers.CharField(source='produit.designation', read_only=True, allow_null=True)
    categorie_nom = serializers.CharField(source='categorie.nom', read_only=True, allow_null=True)
    type_promotion_display = serializers.CharField(source='get_type_promotion_display', read_only=True)
    statut_display = serializers.CharField(source='get_statut_display', read_only=True)
    is_valid = serializers.SerializerMethodField()
    resume = serializers.SerializerMethodField()

    class Meta:
        model = Promotion
        fields = [
            'id', 'code', 'nom', 'type_promotion', 'type_promotion_display',
            'produit', 'produit_designation', 'categorie', 'categorie_nom',
            'date_debut', 'date_fin',
            'statut', 'statut_display', 'is_valid',
            'usage_actuel', 'usage_maximum',
            'priorite', 'resume'
        ]

    def get_is_valid(self, obj):
        return obj.is_valid()

    def get_resume(self, obj):
        """Génère un résumé textuel de la promotion"""
        if obj.type_promotion == 'pourcentage':
            return f"-{obj.valeur_pourcentage}%"
        elif obj.type_promotion == 'valeur_fixe':
            symbol = obj.currency.symbol if obj.currency else 'DA'
            return f"-{obj.valeur_fixe} {symbol}"
        elif obj.type_promotion == 'prix_special':
            symbol = obj.currency.symbol if obj.currency else 'DA'
            return f"{obj.prix_special} {symbol}"
        elif obj.type_promotion == 'achetez_x_payez_y':
            return f"Achetez {obj.quantite_achat}, payez {obj.quantite_offerte}"
        elif obj.type_promotion == 'achetez_x_offert_y':
            return f"Achetez {obj.quantite_achat}, {obj.quantite_offerte} offert(s)"
        return obj.nom


class PromotionUsageSerializer(serializers.ModelSerializer):
    """Serializer pour le suivi d'utilisation des promotions"""
    promotion_code = serializers.CharField(source='promotion.code', read_only=True)
    promotion_nom = serializers.CharField(source='promotion.nom', read_only=True)
    client_nom = serializers.CharField(source='client.nom', read_only=True)
    vente_numero = serializers.CharField(source='vente.numero', read_only=True, allow_null=True)

    class Meta:
        model = PromotionUsage
        fields = [
            'id', 'promotion', 'promotion_code', 'promotion_nom',
            'client', 'client_nom',
            'vente', 'vente_numero',
            'date_utilisation', 'montant_economise'
        ]
        read_only_fields = ['date_utilisation']


class PromotionSimulationSerializer(serializers.Serializer):
    """Serializer pour simuler l'application d'une promotion"""
    promotion_id = serializers.IntegerField()
    produit_id = serializers.IntegerField()
    quantite = serializers.IntegerField(min_value=1)
    type_conditionnement = serializers.ChoiceField(
        choices=['unite', 'carton', 'colis', 'palette'],
        default='unite'
    )
    type_prix_id = serializers.IntegerField(required=False, allow_null=True)

    def validate(self, data):
        # Vérifier que la promotion existe
        try:
            promotion = Promotion.objects.get(id=data['promotion_id'])
            data['promotion'] = promotion
        except Promotion.DoesNotExist:
            raise serializers.ValidationError({'promotion_id': 'Promotion non trouvée.'})

        # Vérifier que le produit existe
        try:
            produit = Produit.objects.get(id=data['produit_id'])
            data['produit'] = produit
        except Produit.DoesNotExist:
            raise serializers.ValidationError({'produit_id': 'Produit non trouvé.'})

        # Vérifier que la promotion s'applique au produit
        if not promotion.is_applicable_to_product(produit):
            raise serializers.ValidationError({
                'promotion_id': 'Cette promotion ne s\'applique pas à ce produit.'
            })

        return data

    def get_simulation_result(self):
        """Calcule le résultat de la simulation"""
        data = self.validated_data
        promotion = data['promotion']
        produit = data['produit']
        quantite = data['quantite']
        type_conditionnement = data['type_conditionnement']

        # Récupérer le prix selon le conditionnement
        prix_unitaire = produit.prixU
        conditionnement = produit.conditionnements.filter(is_active=True).first()

        if type_conditionnement == 'carton' and conditionnement:
            quantite_unites = quantite * conditionnement.unites_par_carton
            prix_base = conditionnement.get_prix_carton_calcule()
        elif type_conditionnement == 'colis' and conditionnement:
            quantite_unites = quantite * conditionnement.get_unites_par_colis()
            prix_base = conditionnement.get_prix_colis_calcule()
        else:
            quantite_unites = quantite
            prix_base = prix_unitaire

        # Prix sans promotion
        prix_total_sans_promo = prix_base * quantite

        # Prix avec promotion
        prix_total_avec_promo = promotion.calculer_prix_promotion(prix_base, quantite)

        # Calcul pour offres spéciales
        offre_speciale = promotion.calculer_offre_speciale(quantite)

        # Économie
        economie = promotion.get_economie(prix_base, quantite)

        return {
            'produit': {
                'id': produit.id,
                'reference': produit.reference,
                'designation': produit.designation,
                'prix_unitaire': float(prix_unitaire)
            },
            'promotion': {
                'id': promotion.id,
                'code': promotion.code,
                'nom': promotion.nom,
                'type': promotion.type_promotion
            },
            'conditionnement': type_conditionnement,
            'quantite_demandee': quantite,
            'quantite_en_unites': quantite_unites,
            'prix_unitaire_base': float(prix_base),
            'prix_total_sans_promotion': float(prix_total_sans_promo),
            'prix_total_avec_promotion': float(prix_total_avec_promo),
            'economie_montant': float(economie['montant']),
            'economie_pourcentage': float(economie['pourcentage']),
            'offre_speciale': {
                'quantite_a_payer': offre_speciale['quantite_a_payer'],
                'quantite_gratuite': offre_speciale['quantite_gratuite'],
                'quantite_totale': offre_speciale['quantite_totale']
            }
        }


# ==========================================
# SERIALIZERS SECTEURS
# ==========================================

class SecteurSerializer(serializers.ModelSerializer):
    """Serializer pour les secteurs géographiques/commerciaux"""
    clients_count = serializers.SerializerMethodField()

    class Meta:
        model = Secteur
        fields = [
            'id', 'company', 'code', 'nom', 'description', 'couleur',
            'is_active', 'clients_count', 'created_at', 'updated_at'
        ]
        read_only_fields = ['company', 'created_at', 'updated_at']

    def get_clients_count(self, obj):
        return obj.get_clients_count()

    def validate_code(self, value):
        """Code unique dans l'entreprise : refus clair (400) au lieu d'une erreur 500
        (IntegrityError sur unique_together company + code)."""
        value = (value or '').strip().upper()
        request = self.context.get('request')
        company = getattr(request, 'company', None)
        if self.instance is not None:
            company = self.instance.company
        qs = Secteur.objects.filter(company=company, code__iexact=value)
        if self.instance is not None:
            qs = qs.exclude(pk=self.instance.pk)
        existant = qs.first()
        if existant is not None:
            raise serializers.ValidationError(
                f"Ce code de secteur existe déjà (secteur « {existant.nom} »). Pour corriger : "
                "choisissez un autre code, ou modifiez le secteur existant.")
        return value
