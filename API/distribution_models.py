"""
Modèles pour la gestion de la distribution mobile
"""
from django.db import models
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.utils import timezone
from decimal import Decimal
import json

User = get_user_model()


class LivreurDistribution(models.Model):
    """Livreur / Distributeur mobile pour le système de tournées"""
    STATUS_CHOICES = [
        ('actif', 'Actif'),
        ('inactif', 'Inactif'),
        ('conge', 'En congé'),
        ('suspendu', 'Suspendu'),
    ]

    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='livreur_distribution_profile', null=True, blank=True)
    matricule = models.CharField('Matricule', max_length=20, unique=True)
    nom = models.CharField('Nom complet', max_length=200)
    telephone = models.CharField('Téléphone', max_length=20)
    email = models.EmailField('Email', blank=True)

    # Van/Véhicule
    vehicule_immatriculation = models.CharField('Immatriculation', max_length=20, blank=True)
    vehicule_marque = models.CharField('Marque du véhicule', max_length=100, blank=True)

    # Position GPS en temps réel
    current_lat = models.DecimalField('Latitude actuelle', max_digits=10, decimal_places=7, null=True, blank=True,
                                     help_text='Position GPS actuelle du livreur')
    current_lng = models.DecimalField('Longitude actuelle', max_digits=10, decimal_places=7, null=True, blank=True,
                                     help_text='Position GPS actuelle du livreur')
    last_location_update = models.DateTimeField('Dernière mise à jour GPS', null=True, blank=True,
                                                help_text='Horodatage de la dernière position GPS')

    # Statut
    statut = models.CharField('Statut', max_length=20, choices=STATUS_CHOICES, default='actif')
    date_embauche = models.DateField('Date d\'embauche', null=True, blank=True)

    # Entrepôt mobile (stock du van)
    entrepot = models.ForeignKey('Warehouse', on_delete=models.SET_NULL, null=True,
                                 related_name='livreur_associe',
                                 help_text='Entrepôt mobile associé au van')

    # Clients assignés à ce livreur
    clients_assignes = models.ManyToManyField('Client', blank=True,
                                              related_name='livreurs_assignes',
                                              help_text='Clients assignés à ce livreur pour les tournées')

    # Métadonnées
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Livreur Distribution'
        verbose_name_plural = 'Livreurs Distribution'
        ordering = ['nom']
        db_table = 'api_livreur_distribution'

    def __str__(self):
        return f"{self.matricule} - {self.nom}"

    def tournees_actives(self):
        """Retourne les tournées actives du livreur"""
        return self.tournees.filter(
            statut__in=['planifiee', 'en_cours']
        )


class TourneeMobile(models.Model):
    """Tournée journalière d'un livreur"""
    STATUT_CHOICES = [
        ('planifiee', 'Planifiée'),
        ('en_cours', 'En cours'),
        ('terminee', 'Terminée'),
        ('annulee', 'Annulée'),
        ('cloturee', 'Clôturée et verrouillée'),
    ]

    livreur = models.ForeignKey(LivreurDistribution, on_delete=models.CASCADE, related_name='tournees')
    date_tournee = models.DateField('Date de la tournée')
    numero_tournee = models.CharField('N° Tournée', max_length=50, unique=True)

    # Statut et suivi
    statut = models.CharField('Statut', max_length=20, choices=STATUT_CHOICES, default='planifiee')
    heure_debut = models.TimeField('Heure de début', null=True, blank=True)
    heure_fin = models.TimeField('Heure de fin', null=True, blank=True)

    # Géolocalisation
    position_depart_lat = models.DecimalField('Latitude départ', max_digits=10, decimal_places=7, null=True, blank=True)
    position_depart_lng = models.DecimalField('Longitude départ', max_digits=10, decimal_places=7, null=True, blank=True)
    position_fin_lat = models.DecimalField('Latitude fin', max_digits=10, decimal_places=7, null=True, blank=True)
    position_fin_lng = models.DecimalField('Longitude fin', max_digits=10, decimal_places=7, null=True, blank=True)

    # Distance parcourue (en km)
    distance_km = models.DecimalField('Distance (km)', max_digits=10, decimal_places=2, null=True, blank=True)

    # Argent de départ prédéfini
    argent_depart = models.DecimalField('Argent de départ', max_digits=12, decimal_places=2, default=0,
                                        help_text='Montant prédéfini donné au livreur en début de tournée')

    # Entrepôt / van de départ choisi pour cette tournée
    entrepot_depart = models.ForeignKey('Warehouse', on_delete=models.SET_NULL, null=True, blank=True,
                                        related_name='tournees_depart',
                                        verbose_name='Entrepôt de départ',
                                        help_text="Entrepôt / van de départ de la tournée (reporté sur la fiche du livreur)")

    # Code de prix à utiliser pour les ventes de cette tournée
    code_prix = models.ForeignKey('CodePrix', on_delete=models.SET_NULL, null=True, blank=True,
                                  related_name='tournees_mobiles',
                                  help_text='Code de prix à utiliser pour les ventes (STANDARD, AID, RAMADAN, etc.)')

    # Clôture
    est_cloturee = models.BooleanField('Clôturée', default=False)
    date_cloture = models.DateTimeField('Date de clôture', null=True, blank=True)
    cloturee_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True,
                                     related_name='tournees_cloturees')

    # Notes
    notes = models.TextField('Notes', blank=True)

    # Métadonnées
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name='tournees_creees')

    # Multi-tenancy
    company = models.ForeignKey('Company', on_delete=models.CASCADE, related_name='tournees_mobiles',
                               null=True, blank=True,  # Temporarily nullable for migration
                               help_text='Entreprise à laquelle appartient cet enregistrement')

    class Meta:
        verbose_name = 'Tournée'
        verbose_name_plural = 'Tournées'
        ordering = ['-date_tournee', 'numero_tournee']
        unique_together = [['livreur', 'date_tournee']]

    def __str__(self):
        return f"{self.numero_tournee} - {self.livreur.nom} - {self.date_tournee}"

    def clean(self):
        if self.est_cloturee and self.statut not in ['terminee', 'cloturee']:
            raise ValidationError('Une tournée ne peut être clôturée que si elle est terminée.')

    def cloturer(self, user):
        """Clôturer et verrouiller la tournée"""
        if self.est_cloturee:
            raise ValidationError('Cette tournée est déjà clôturée.')

        self.est_cloturee = True
        self.statut = 'cloturee'
        self.date_cloture = timezone.now()
        self.cloturee_par = user
        self.save()

    def stats(self):
        """Statistiques de la tournée"""
        # Comptage en mémoire : profite du prefetch_related('arrets') des listes
        # (avant : 4 requêtes COUNT par tournée affichée).
        statuts = [a.statut for a in self.arrets.all()]
        total_arrets = len(statuts)
        arrets_livres = statuts.count('livre')
        arrets_echec = statuts.count('echec')
        arrets_en_attente = statuts.count('en_attente')

        try:
            ca_total = float(sum(
                vente.montant_total for vente in self.ventes.all()
            ))
        except Exception:
            ca_total = 0

        return {
            'total_arrets': total_arrets,
            'arrets_livres': arrets_livres,
            'arrets_echec': arrets_echec,
            'arrets_en_attente': arrets_en_attente,
            'taux_reussite': round((arrets_livres / total_arrets * 100) if total_arrets > 0 else 0, 2),
            'ca_total': ca_total,
        }


class ArretTourneeMobile(models.Model):
    """Arrêt client dans une tournée"""
    STATUT_CHOICES = [
        ('en_attente', 'En attente'),
        ('livre', 'Livré'),
        ('echec', 'Échec'),
        ('reporte', 'Reporté'),
    ]

    tournee = models.ForeignKey(TourneeMobile, on_delete=models.CASCADE, related_name='arrets')
    client = models.ForeignKey('Client', on_delete=models.CASCADE, related_name='arrets')
    ordre_passage = models.PositiveIntegerField('Ordre de passage', default=1)

    # Statut
    statut = models.CharField('Statut', max_length=20, choices=STATUT_CHOICES, default='en_attente')

    # Horaires
    heure_prevue = models.TimeField('Heure prévue', null=True, blank=True)
    heure_arrivee = models.DateTimeField('Heure d\'arrivée', null=True, blank=True)
    heure_depart = models.DateTimeField('Heure de départ', null=True, blank=True)

    # Géolocalisation
    latitude = models.DecimalField('Latitude', max_digits=10, decimal_places=7, null=True, blank=True)
    longitude = models.DecimalField('Longitude', max_digits=10, decimal_places=7, null=True, blank=True)

    # Preuve de livraison
    signature_base64 = models.TextField('Signature (base64)', blank=True)
    photo_livraison = models.ImageField('Photo de livraison', upload_to='livraisons/', null=True, blank=True)
    nom_receptionnaire = models.CharField('Nom du réceptionnaire', max_length=200, blank=True)

    # En cas d'échec
    motif_echec = models.CharField('Motif d\'échec', max_length=200, blank=True)
    notes_echec = models.TextField('Notes échec', blank=True)

    # Notes
    notes = models.TextField('Notes', blank=True)


    # Multi-tenancy
    company = models.ForeignKey('Company', on_delete=models.CASCADE, related_name='arrets_tournees_mobiles',
                               null=True, blank=True,  # Temporarily nullable for migration
                               help_text='Entreprise à laquelle appartient cet enregistrement')

    # Métadonnées
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Arrêt tournée'
        verbose_name_plural = 'Arrêts tournées'
        ordering = ['tournee', 'ordre_passage']
        unique_together = [['tournee', 'ordre_passage']]

    def __str__(self):
        return f"Arrêt {self.ordre_passage} - {self.client.nom} ({self.tournee.numero_tournee})"

    def clean(self):
        if self.tournee.est_cloturee:
            raise ValidationError('Impossible de modifier un arrêt d\'une tournée clôturée.')


class VenteTourneeMobile(models.Model):
    """Vente effectuée lors d'une tournée"""
    TYPE_PAIEMENT_CHOICES = [
        ('especes', 'Espèces'),
        ('carte', 'Carte'),
        ('cheque', 'Chèque'),
        ('credit', 'À crédit'),
        ('virement', 'Virement'),
    ]

    tournee = models.ForeignKey(TourneeMobile, on_delete=models.CASCADE, related_name='ventes',
                                null=True, blank=True, help_text='Tournée associée (optionnel pour ventes directes)')
    arret = models.ForeignKey(ArretTourneeMobile, on_delete=models.CASCADE, related_name='ventes',
                             null=True, blank=True, help_text='Arrêt associé (optionnel pour ventes directes)')
    client = models.ForeignKey('Client', on_delete=models.CASCADE, related_name='ventes_tournees')

    # Référence
    numero_vente = models.CharField('N° Vente', max_length=50, unique=True, blank=True)
    # Identifiant généré par l'application mobile : sert à reconnaître un renvoi de la
    # même vente (retry après timeout) et à ne pas la créer ni déduire le stock deux fois.
    app_id = models.CharField('ID application', max_length=200, unique=True, null=True,
                              blank=True, editable=False)
    date_vente = models.DateTimeField('Date vente', default=timezone.now)

    # Montants
    montant_ht = models.DecimalField('Montant HT', max_digits=12, decimal_places=2, default=0)
    montant_tva = models.DecimalField('Montant TVA', max_digits=12, decimal_places=2, default=0)
    montant_total = models.DecimalField('Montant total TTC', max_digits=12, decimal_places=2, default=0)

    # Paiement
    type_paiement = models.CharField('Type de paiement', max_length=20, choices=TYPE_PAIEMENT_CHOICES)
    montant_paye = models.DecimalField('Montant payé', max_digits=12, decimal_places=2, default=0)
    montant_rendu = models.DecimalField('Monnaie rendue', max_digits=12, decimal_places=2, default=0)

    # Synchronisation
    est_synchronise = models.BooleanField('Synchronisé', default=False)
    date_synchronisation = models.DateTimeField('Date synchronisation', null=True, blank=True)

    # Notes
    notes = models.TextField('Notes', blank=True)


    bon_livraison = models.ForeignKey('BonLivraison', on_delete=models.SET_NULL,
                                      null=True, blank=True, related_name='ventes_mobiles')

    # Multi-tenancy
    company = models.ForeignKey('Company', on_delete=models.CASCADE, related_name='ventes_tournees_mobiles',
                               null=True, blank=True,  # Temporarily nullable for migration
                               help_text='Entreprise à laquelle appartient cet enregistrement')

    # Métadonnées
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Vente tournée'
        verbose_name_plural = 'Ventes tournées'
        ordering = ['-date_vente']

    def __str__(self):
        return f"{self.numero_vente} - {self.client.nom} - {self.montant_total}DA"

    def save(self, *args, **kwargs):
        # Vérifier si la tournée est clôturée (seulement si une tournée existe)
        if self.tournee_id and self.tournee.est_cloturee and not self.pk:
            raise ValidationError('Impossible d\'ajouter une vente à une tournée clôturée.')
        super().save(*args, **kwargs)


class LigneVenteTourneeMobile(models.Model):
    """Ligne de vente dans une vente tournée"""
    vente = models.ForeignKey(VenteTourneeMobile, on_delete=models.CASCADE, related_name='lignes')
    produit = models.ForeignKey('Produit', on_delete=models.CASCADE, related_name='lignes_ventes_tournees')

    quantite = models.DecimalField('Quantité', max_digits=10, decimal_places=2)
    prix_unitaire = models.DecimalField('Prix unitaire', max_digits=10, decimal_places=2)
    taux_tva = models.DecimalField('Taux TVA (%)', max_digits=5, decimal_places=2, default=20)

    montant_ht = models.DecimalField('Montant HT', max_digits=12, decimal_places=2)
    montant_tva = models.DecimalField('Montant TVA', max_digits=12, decimal_places=2)
    montant_ttc = models.DecimalField('Montant TTC', max_digits=12, decimal_places=2)


    # Multi-tenancy
    company = models.ForeignKey('Company', on_delete=models.CASCADE, related_name='lignes_ventes_tournees_mobiles',
                               null=True, blank=True,  # Temporarily nullable for migration
                               help_text='Entreprise à laquelle appartient cet enregistrement')

    # Métadonnées
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Ligne vente tournée'
        verbose_name_plural = 'Lignes ventes tournées'

    def __str__(self):
        return f"{self.produit.designation} x {self.quantite}"

    def save(self, *args, **kwargs):
        from decimal import Decimal
        # Calcul automatique des montants
        self.montant_ht = self.quantite * self.prix_unitaire
        self.montant_tva = self.montant_ht * (self.taux_tva / Decimal('100'))
        self.montant_ttc = self.montant_ht + self.montant_tva
        super().save(*args, **kwargs)


class RapportCaisseMobile(models.Model):
    """Rapport de caisse quotidienne d'une tournée"""
    STATUT_CHOICES = [
        ('ouvert', 'Ouvert'),
        ('valide', 'Validé'),
        ('cloture', 'Clôturé'),
    ]

    tournee = models.OneToOneField(TourneeMobile, on_delete=models.CASCADE, related_name='rapport_caisse')

    # Fonds de départ
    fonds_depart = models.DecimalField('Fonds de départ', max_digits=12, decimal_places=2, default=0)

    # Encaissements
    total_especes = models.DecimalField('Total espèces', max_digits=12, decimal_places=2, default=0)
    total_cartes = models.DecimalField('Total cartes', max_digits=12, decimal_places=2, default=0)
    total_cheques = models.DecimalField('Total chèques', max_digits=12, decimal_places=2, default=0)
    total_credits = models.DecimalField('Total à crédit', max_digits=12, decimal_places=2, default=0)
    total_encaissements = models.DecimalField('Total encaissements', max_digits=12, decimal_places=2, default=0)
    # Espèces reçues pendant la tournée, recalculées par le serveur (contrôle de la déclaration)
    especes_serveur = models.DecimalField('Espèces calculées (serveur)', max_digits=12, decimal_places=2, default=0)

    # Dépenses
    carburant = models.DecimalField('Carburant', max_digits=10, decimal_places=2, default=0)
    reparations = models.DecimalField('Réparations', max_digits=10, decimal_places=2, default=0)
    autres_depenses = models.DecimalField('Autres dépenses', max_digits=10, decimal_places=2, default=0)
    total_depenses = models.DecimalField('Total dépenses', max_digits=10, decimal_places=2, default=0)

    # Solde final
    solde_final_theorique = models.DecimalField('Solde théorique', max_digits=12, decimal_places=2, default=0)
    solde_final_reel = models.DecimalField('Solde réel', max_digits=12, decimal_places=2, default=0)
    ecart = models.DecimalField('Écart', max_digits=12, decimal_places=2, default=0)

    # Détail des billets retournés (JSON)
    detail_billets = models.JSONField('Détail des billets', blank=True, null=True,
                                      help_text='Détail des billets et pièces retournés: {\"2000\": 5, \"1000\": 3, \"500\": 10, ...}')

    # Justification écart
    justification_ecart = models.TextField('Justification écart', blank=True)

    # Statut
    statut = models.CharField('Statut', max_length=20, choices=STATUT_CHOICES, default='ouvert')

    # Validation
    valide_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name='rapports_caisse_valides')
    date_validation = models.DateTimeField('Date validation', null=True, blank=True)

    # Alertes
    a_des_anomalies = models.BooleanField('Anomalies détectées', default=False)
    notes_anomalies = models.TextField('Notes anomalies', blank=True)


    # Multi-tenancy
    company = models.ForeignKey('Company', on_delete=models.CASCADE, related_name='rapports_caisses_mobiles',
                               null=True, blank=True,  # Temporarily nullable for migration
                               help_text='Entreprise à laquelle appartient cet enregistrement')

    # Métadonnées
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Rapport de caisse'
        verbose_name_plural = 'Rapports de caisse'
        ordering = ['-created_at']

    def __str__(self):
        return f"Caisse {self.tournee.numero_tournee} - {self.statut}"

    def especes_calculees(self):
        """Argent (espèces) réellement reçu pendant la tournée, calculé par le serveur :
        ventes (payé - rendu, hors chèque/carte/virement) + acomptes et paiements de commandes
        + règlements de crédits de ventes + remboursements de dettes, en espèces."""
        from decimal import Decimal
        from django.db.models import Sum, F
        from API.models import PaiementSolde
        t = self.tournee
        z = Decimal('0')
        ventes_qs = VenteTourneeMobile.objects.filter(tournee=t).exclude(type_paiement__in=['cheque', 'carte', 'virement'])
        # payé - rendu AU MOMENT DE LA VENTE : les règlements de crédit ultérieurs augmentent
        # montant_paye, mais ils sont comptés à part (dans la tournée où ils ont été reçus)
        ventes = ((ventes_qs.aggregate(s=Sum(F('montant_paye') - F('montant_rendu')))['s'] or z)
                  - (EncaissementVente.objects.filter(vente__in=ventes_qs).aggregate(s=Sum('montant'))['s'] or z))
        enc_cmd = (EncaissementCommande.objects.filter(tournee=t, type_paiement='especes')
                   .aggregate(s=Sum('montant'))['s'] or z)
        enc_vte = (EncaissementVente.objects.filter(tournee=t, type_paiement='especes')
                   .aggregate(s=Sum('montant'))['s'] or z)
        soldes = (PaiementSolde.objects.filter(tournee=t, mode_paiement__in=['especes', 'espece'])
                  .aggregate(s=Sum('montant'))['s'] or z)
        ventes_pc = (PaiementClient.objects.filter(tournee=t, mode_paiement='especes')
                     .aggregate(s=Sum('montant_ventes_pc'))['s'] or z)
        return ventes + enc_cmd + enc_vte + soldes + ventes_pc

    def calculer_totaux(self):
        """Recalcule tous les totaux"""
        # Total encaissements
        self.total_encaissements = (
            self.total_especes +
            self.total_cartes +
            self.total_cheques +
            self.total_credits
        )

        # Total dépenses
        self.total_depenses = (
            self.carburant +
            self.reparations +
            self.autres_depenses
        )

        # Solde théorique
        # Solde théorique calculé par le SERVEUR (avant : à partir des chiffres déclarés par le
        # téléphone, jamais vérifiés) : fonds de départ de la tournée + espèces réellement
        # reçues d'après les ventes et paiements enregistrés - dépenses.
        self.especes_serveur = self.especes_calculees()
        fonds = self.tournee.argent_depart if (self.tournee.argent_depart or 0) > 0 else self.fonds_depart
        self.solde_final_theorique = (
            fonds +
            self.especes_serveur -
            self.total_depenses
        )

        # Écart
        self.ecart = self.solde_final_reel - self.solde_final_theorique

        # Détection anomalies : écart de caisse, ou espèces déclarées par le téléphone
        # différentes de celles calculées par le serveur
        if abs(self.ecart) > 10 or abs((self.total_especes or 0) - self.especes_serveur) > 10:  # Seuil de 10DA
            self.a_des_anomalies = True

        self.save()

    def valider(self, user):
        """Valider le rapport de caisse"""
        if self.statut == 'cloture':
            raise ValidationError('Le rapport est déjà clôturé.')

        self.calculer_totaux()
        self.statut = 'valide'
        self.valide_par = user
        self.date_validation = timezone.now()
        self.save()


class DepenseTourneeMobile(models.Model):
    """Dépense effectuée pendant une tournée"""
    TYPE_DEPENSE_CHOICES = [
        ('carburant', 'Carburant'),
        ('reparation', 'Réparation'),
        ('peage', 'Péage'),
        ('parking', 'Parking'),
        ('repas', 'Repas'),
        ('autre', 'Autre'),
    ]

    rapport_caisse = models.ForeignKey(RapportCaisseMobile, on_delete=models.CASCADE, related_name='depenses')
    type_depense = models.CharField('Type de dépense', max_length=20, choices=TYPE_DEPENSE_CHOICES)
    montant = models.DecimalField('Montant', max_digits=10, decimal_places=2)
    description = models.CharField('Description', max_length=200)

    # Justificatif
    photo_recu = models.ImageField('Photo du reçu', upload_to='depenses/', null=True, blank=True)

    # Métadonnées
    date_depense = models.DateTimeField('Date dépense', default=timezone.now)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Dépense tournée'
        verbose_name_plural = 'Dépenses tournées'
        ordering = ['-date_depense']

    def __str__(self):
        return f"{self.type_depense} - {self.montant}DA"


class SyncLogMobile(models.Model):
    """Journal de synchronisation entre mobile et serveur"""
    TYPE_SYNC_CHOICES = [
        ('push', 'Push (Mobile -> Serveur)'),
        ('pull', 'Pull (Serveur -> Mobile)'),
    ]

    STATUT_CHOICES = [
        ('en_cours', 'En cours'),
        ('succes', 'Succès'),
        ('echec', 'Échec'),
        ('partiel', 'Partiel'),
    ]

    livreur = models.ForeignKey(LivreurDistribution, on_delete=models.CASCADE, related_name='sync_logs')
    type_sync = models.CharField('Type de sync', max_length=10, choices=TYPE_SYNC_CHOICES)
    statut = models.CharField('Statut', max_length=20, choices=STATUT_CHOICES)

    # Données synchronisées
    nb_tournees = models.PositiveIntegerField('Nb tournées', default=0)
    nb_ventes = models.PositiveIntegerField('Nb ventes', default=0)
    nb_arrets = models.PositiveIntegerField('Nb arrêts', default=0)

    # Détails
    message = models.TextField('Message', blank=True)
    erreur_details = models.TextField('Détails erreur', blank=True)

    # Métadonnées
    date_sync = models.DateTimeField('Date synchronisation', default=timezone.now)
    duree_secondes = models.PositiveIntegerField('Durée (sec)', null=True, blank=True)

    # Device info
    device_id = models.CharField('ID Device', max_length=100, blank=True)
    app_version = models.CharField('Version app', max_length=20, blank=True)

    class Meta:
        verbose_name = 'Log de synchronisation'
        verbose_name_plural = 'Logs de synchronisation'
        ordering = ['-date_sync']

    def __str__(self):
        return f"{self.type_sync} - {self.livreur.nom} - {self.statut} - {self.date_sync}"


#####################
# Commandes Clients #
#####################

class CommandeClient(models.Model):
    """
    Commande passée par un livreur pour un client
    (pour livraison ultérieure, sans limite de stock)
    """
    STATUT_CHOICES = (
        ('pending', 'En attente'),
        ('confirmed', 'Confirmée'),
        ('preparing', 'En préparation'),
        ('ready', 'Prête'),
        ('delivered', 'Livrée'),
        ('cancelled', 'Annulée'),
    )

    TYPE_PAIEMENT_CHOICES = (
        ('especes', 'Espèces'),
        ('carte', 'Carte bancaire'),
        ('cheque', 'Chèque'),
        ('credit', 'À crédit'),
        ('virement', 'Virement'),
        ('non_paye', 'Non payé'),
    )

    # Référence unique
    reference = models.CharField(max_length=100, unique=True, blank=True)

    # Relations
    company = models.ForeignKey('Company', on_delete=models.CASCADE, related_name='commandes_clients',
                               null=True, blank=True,
                               help_text='Entreprise - auto-assignée depuis le client si non fournie')
    client = models.ForeignKey('Client', on_delete=models.PROTECT, related_name='commandes')
    livreur = models.ForeignKey(LivreurDistribution, on_delete=models.PROTECT, related_name='commandes_prises')
    # Vendeur (prévendeur) qui a passé la commande. Contrairement à `livreur`, il ne change
    # pas quand la commande est affectée à un autre livreur pour la livraison.
    passee_par = models.ForeignKey(LivreurDistribution, on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name='commandes_passees',
                                   help_text='Vendeur qui a passé la commande (ne change pas à l\'affectation)')
    # Tournée pendant laquelle la commande a été prise (envoyée par l'app mobile)
    tournee = models.ForeignKey(TourneeMobile, on_delete=models.SET_NULL, null=True, blank=True,
                                related_name='commandes', help_text='Tournée pendant laquelle la commande a été prise')
    # Tournée pendant laquelle la commande a été livrée (envoyée par l'app mobile à la livraison)
    tournee_livraison = models.ForeignKey(TourneeMobile, on_delete=models.SET_NULL, null=True, blank=True,
                                          related_name='commandes_livrees',
                                          help_text='Tournée pendant laquelle la commande a été livrée')

    # Informations de la commande
    statut = models.CharField(max_length=20, choices=STATUT_CHOICES, default='pending')
    date_commande = models.DateTimeField(auto_now_add=True)
    date_livraison_souhaitee = models.DateField(null=True, blank=True)
    date_livraison_reelle = models.DateTimeField(null=True, blank=True)

    # Montants
    montant_total_ht = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    montant_total_ttc = models.DecimalField(max_digits=10, decimal_places=2, default=0)

    # Paiement
    est_paye = models.BooleanField('Est payé', default=False,
                                   help_text='Indique si la commande a été payée')
    type_paiement = models.CharField('Type de paiement', max_length=20,
                                    choices=TYPE_PAIEMENT_CHOICES, default='non_paye',
                                    help_text='Mode de paiement utilisé')
    montant_paye = models.DecimalField('Montant payé', max_digits=12, decimal_places=2, default=0,
                                      help_text='Montant déjà payé (peut être partiel)')
    date_paiement = models.DateTimeField('Date de paiement', null=True, blank=True,
                                        help_text='Date à laquelle le paiement a été effectué')

    # Notes
    notes = models.TextField(blank=True, null=True)
    notes_preparation = models.TextField(blank=True, null=True)
    # Produits retirés de la commande après sa création (modification par le vendeur ou depuis
    # le site) : [{produit, designation, reference, quantite_commandee}]. Ils n'ont plus de ligne,
    # on garde ici ce que le client avait commandé.
    lignes_retirees = models.JSONField(default=list, blank=True)

    # Métadonnées
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    synced_at = models.DateTimeField(null=True, blank=True)

    # ID depuis l'app mobile (pour éviter les doublons)
    app_id = models.CharField(max_length=200, unique=True, null=True, blank=True)

    class Meta:
        db_table = 'distribution_commande_client'
        verbose_name = 'Commande client'
        verbose_name_plural = 'Commandes clients'
        ordering = ['-date_commande']
        indexes = [
            models.Index(fields=['company', 'statut']),
            models.Index(fields=['livreur', 'date_commande']),
            models.Index(fields=['client', 'statut']),
            models.Index(fields=['app_id']),
        ]

    def __str__(self):
        return f"Commande {self.reference} - {self.client} ({self.statut})"

    def save(self, *args, **kwargs):
        # Auto-assigner la company depuis le client si non fournie
        if not self.company and self.client_id:
            # Si on a déjà l'objet client chargé
            if hasattr(self, '_client_cache') or self.client:
                self.company = self.client.company
            # Sinon, récupérer juste la company du client sans charger tout l'objet
            else:
                from .models import Client
                client_company = Client.objects.filter(id=self.client_id).values_list('company_id', flat=True).first()
                if client_company:
                    from .models import Company
                    self.company_id = client_company

        # Générer la référence si elle n'existe pas
        if not self.reference:
            self.reference = self.generer_reference()

        super().save(*args, **kwargs)

    def noter_ligne_retiree(self, ligne):
        """Garde la trace d'une ligne supprimée après la commande (à appeler avant ligne.delete()).
        Un produit ajouté après coup puis retiré (commandé = 0) n'est pas gardé."""
        from decimal import Decimal
        commandee = ligne.quantite_commandee if ligne.quantite_commandee is not None else ligne.quantite
        if not commandee or Decimal(commandee) <= 0:
            return
        reste = [r for r in (self.lignes_retirees or []) if str(r.get('produit')) != str(ligne.produit_id)]
        reste.append({
            'produit': ligne.produit_id,
            'designation': ligne.produit.designation,
            'reference': ligne.produit.reference,
            'quantite_commandee': str(commandee),
        })
        self.lignes_retirees = reste

    def reprendre_ligne_retiree(self, produit_id):
        """Produit remis dans la commande : retourne sa quantité commandée d'origine (et le retire
        de la liste des produits retirés), ou 0 s'il n'avait pas été commandé au départ."""
        from decimal import Decimal
        quantite = Decimal('0')
        reste = []
        for r in (self.lignes_retirees or []):
            if str(r.get('produit')) == str(produit_id):
                quantite = Decimal(str(r.get('quantite_commandee') or 0))
            else:
                reste.append(r)
        self.lignes_retirees = reste
        return quantite

    def generer_reference(self):
        """Génère une référence unique pour la commande"""
        from django.db.models import Max
        import re

        date_str = self.date_commande.strftime('%Y%m%d') if self.date_commande else timezone.now().strftime('%Y%m%d')
        prefix = f"CMD-{date_str}-"

        # Trouver le dernier numéro du jour
        last_cmd = CommandeClient.objects.filter(
            reference__startswith=prefix
        ).aggregate(Max('reference'))['reference__max']

        if last_cmd:
            match = re.search(r'-(\d+)$', last_cmd)
            if match:
                counter = int(match.group(1)) + 1
            else:
                counter = 1
        else:
            counter = 1

        return f"{prefix}{counter:04d}"

    def calculer_totaux(self):
        """Recalcule les montants totaux à partir des lignes"""
        lignes = self.lignes.all()
        self.montant_total_ht = sum(ligne.montant_ht for ligne in lignes)
        self.montant_total_ttc = sum(ligne.montant_ttc for ligne in lignes)
        self.save(update_fields=['montant_total_ht', 'montant_total_ttc'])

    def affecter_livreur_et_preparer_stock(self, livreur, entrepot_source, user):
        """
        Affecte la commande à un livreur et transfère les produits de l'entrepôt vers le van du livreur.

        Args:
            livreur: Le livreur à qui affecter la commande
            entrepot_source: L'entrepôt depuis lequel prélever les produits
            user: L'utilisateur qui effectue l'opération

        Returns:
            dict: {
                'success': bool,
                'message': str,
                'transfert': TransfertStock ou None,
                'ruptures': list  # Liste des produits en rupture de stock
            }
        """
        from django.core.exceptions import ValidationError
        from django.db import transaction
        from .models import TransfertStock, LigneTransfertStock, ProductStock

        print(f"[AFFECTER METHOD] Début pour commande {self.reference}")
        print(f"[AFFECTER METHOD] Livreur: {livreur.nom}, Van: {livreur.entrepot}")
        print(f"[AFFECTER METHOD] Entrepôt source: {entrepot_source.name}")
        print(f"[AFFECTER METHOD] User: {user.username}")

        # Vérifier que le livreur a un entrepôt (van) assigné
        if not livreur.entrepot:
            print(f"[AFFECTER METHOD] ERREUR: Livreur sans van")
            return {
                'success': False,
                'message': f"Le livreur {livreur.nom} n'a pas de van assigné. Pour corriger : Livreurs → Modifier → « Van/Entrepôt assigné ».",
                'transfert': None,
                'ruptures': []
            }

        # Vérifier que la commande a des lignes
        lignes_count = self.lignes.count()
        print(f"[AFFECTER METHOD] Nombre de lignes de commande: {lignes_count}")
        if not self.lignes.exists():
            print(f"[AFFECTER METHOD] ERREUR: Commande sans lignes")
            return {
                'success': False,
                'message': 'La commande ne contient aucun produit',
                'transfert': None,
                'ruptures': []
            }

        # Vérifier les stocks disponibles avant de créer le transfert
        print(f"[AFFECTER METHOD] Vérification des stocks...")
        # Les quantités des lignes de commande et du stock sont en UNITÉS (l'application
        # mobile convertit déjà la saisie en cartons) : on compare donc unité à unité,
        # et l'équivalent en cartons n'est calculé que pour l'affichage.
        import math
        ruptures = []
        for ligne in self.lignes.all():
            stock_disponible = ProductStock.objects.filter(
                produit=ligne.produit, warehouse=entrepot_source
            ).values_list('quantity', flat=True).first() or 0

            # Pas d'arrondi vers le bas : 2,5 unités demandées en exigent 3 en stock (entier).
            quantite_demandee = int(math.ceil(ligne.quantite))
            print(f"[AFFECTER METHOD] Produit {ligne.produit.designation}: Demandé={quantite_demandee}, Disponible={stock_disponible}")

            if stock_disponible < quantite_demandee:
                print(f"[AFFECTER METHOD] RUPTURE: Produit {ligne.produit.designation} - Manque {quantite_demandee - stock_disponible} unités")
                # Stock du même produit dans les autres dépôts actifs (hors vans) pour aider à choisir
                autres = [
                    {'entrepot_id': wid, 'entrepot': nom, 'quantite': q}
                    for wid, nom, q in ProductStock.objects.filter(
                        produit=ligne.produit, warehouse__is_active=True, quantity__gt=0
                    ).exclude(warehouse=entrepot_source).exclude(
                        warehouse__code__icontains='van'
                    ).order_by('-quantity').values_list('warehouse_id', 'warehouse__name', 'quantity')
                ]
                detail = ', '.join(
                    [f"{stock_disponible} dans {entrepot_source.name}"] +
                    [f"{a['quantite']} dans {a['entrepot']}" for a in autres]
                )
                ruptures.append({
                    'produit': ligne.produit.designation,
                    'reference': ligne.produit.reference,
                    'quantite_demandee': quantite_demandee,
                    'quantite_disponible': stock_disponible,
                    'manquant': quantite_demandee - stock_disponible,
                    'unites_par_carton': ligne.produit.get_unites_par_carton(),
                    'entrepot_controle': entrepot_source.name,
                    'autres_depots': autres,
                    'detail': detail,
                })

        # Si des ruptures de stock sont détectées, retourner l'information
        if ruptures:
            print(f"[AFFECTER METHOD] ERREUR: {len(ruptures)} rupture(s) de stock détectée(s)")
            details = ' ; '.join(f"{r['produit']} : {r['detail']}" for r in ruptures)
            return {
                'success': False,
                'message': (f"Stock insuffisant dans {entrepot_source.name}. {details} "
                            "Pour corriger : choisissez un autre dépôt source, faites un transfert "
                            "vers ce dépôt, ou réduisez les quantités de la commande."),
                'transfert': None,
                'ruptures': ruptures
            }

        # Tout est OK, créer le transfert de stock
        print(f"[AFFECTER METHOD] Stocks OK, création du transfert...")
        try:
            with transaction.atomic():
                # Créer le transfert
                print(f"[AFFECTER METHOD] Création du TransfertStock de {entrepot_source.name} vers {livreur.entrepot.name}")
                transfert = TransfertStock.objects.create(
                    company=self.company,
                    entrepot_source=entrepot_source,
                    entrepot_destination=livreur.entrepot,
                    statut='brouillon',
                    demandeur=user,
                    notes=f'Transfert automatique pour commande {self.reference}'
                )
                print(f"[AFFECTER METHOD] TransfertStock créé: {transfert.numero}")

                # Créer les lignes de transfert
                print(f"[AFFECTER METHOD] Création des lignes de transfert...")
                for ligne in self.lignes.all():
                    LigneTransfertStock.objects.create(
                        transfert=transfert,
                        produit=ligne.produit,
                        quantite=int(math.ceil(ligne.quantite)),  # même arrondi que le contrôle
                        notes=f'Commande {self.reference} - ligne {ligne.id}'
                    )
                    print(f"[AFFECTER METHOD] Ligne créée: {ligne.produit.designation} x {int(math.ceil(ligne.quantite))}")

                # Valider le transfert (cela va effectuer les mouvements de stock)
                print(f"[AFFECTER METHOD] Validation du transfert...")
                transfert.valider(user)
                print(f"[AFFECTER METHOD] Transfert validé, statut: {transfert.statut}")

                # Affecter le livreur à la commande
                print(f"[AFFECTER METHOD] Affectation du livreur à la commande...")
                self.livreur = livreur

                # Changer le statut de la commande
                old_statut = self.statut
                if self.statut == 'pending':
                    self.statut = 'confirmed'

                self.save(update_fields=['livreur', 'statut'])
                print(f"[AFFECTER METHOD] Commande mise à jour: statut {old_statut} -> {self.statut}, livreur={livreur.nom}")

                print(f"[AFFECTER METHOD] SUCCÈS: Affectation terminée")
                return {
                    'success': True,
                    'message': f'Commande affectée au livreur {livreur.nom} et stock transféré vers son van',
                    'transfert': transfert,
                    'ruptures': []
                }

        except ValidationError as e:
            # Cela ne devrait pas arriver car nous avons vérifié avant, mais au cas où
            print(f"[AFFECTER METHOD] ValidationError: {str(e)}")
            import traceback
            traceback.print_exc()
            return {
                'success': False,
                'message': f'Erreur lors du transfert de stock: {str(e)}',
                'transfert': None,
                'ruptures': []
            }
        except Exception as e:
            print(f"[AFFECTER METHOD] Exception: {type(e).__name__}: {str(e)}")
            import traceback
            traceback.print_exc()
            return {
                'success': False,
                'message': f'Erreur inattendue: {str(e)}',
                'transfert': None,
                'ruptures': []
            }

    def livrer_et_deduire_stock_van(self, quantites_livrees=None):
        """
        Marque la commande comme livrée et déduit automatiquement les produits du stock du van du livreur.

        Args:
            quantites_livrees: dict optionnel {produit_id: quantite_livree}
                              Si None, utilise les quantités de la commande

        Returns:
            dict: {
                'success': bool,
                'message': str,
                'mouvements': list  # Liste des mouvements de stock créés
            }
        """
        from django.db import transaction
        from .models import ProductStock, StockMove, Produit

        # Vérifier que la commande a un livreur
        if not self.livreur:
            return {
                'success': False,
                'message': 'La commande n\'a pas de livreur assigné',
                'mouvements': []
            }

        # Vérifier que le livreur a un van
        van = self.livreur.entrepot
        if not van:
            return {
                'success': False,
                'message': f"Le livreur {self.livreur.nom} n'a pas de van assigné. Pour corriger : Livreurs → Modifier → « Van/Entrepôt assigné ».",
                'mouvements': []
            }

        # Vérifier que la commande a des lignes
        if not self.lignes.exists():
            return {
                'success': False,
                'message': 'La commande ne contient aucun produit',
                'mouvements': []
            }

        mouvements_crees = []

        try:
            with transaction.atomic():
                # Pour chaque ligne de commande, décrémenter le stock du van
                for ligne in self.lignes.all():
                    # Déterminer la quantité à déduire
                    if quantites_livrees and ligne.produit.id in quantites_livrees:
                        quantite_a_deduire = int(quantites_livrees[ligne.produit.id])
                    else:
                        quantite_a_deduire = int(ligne.quantite)

                    # Ignorer si quantité = 0
                    if quantite_a_deduire <= 0:
                        continue

                    # Récupérer ou créer le stock du van pour ce produit, puis verrouiller
                    # la ligne pour éviter qu'une déduction concurrente (autre livraison,
                    # ajustement web) ne provoque une perte de mise à jour (lost update).
                    stock_van, created = ProductStock.objects.get_or_create(
                        produit=ligne.produit,
                        warehouse=van,
                        defaults={'quantity': 0}
                    )
                    if not created:
                        stock_van = ProductStock.objects.select_for_update().get(pk=stock_van.pk)

                    # Vérifier que le stock du van est suffisant
                    if stock_van.quantity < quantite_a_deduire:
                        raise ValueError(
                            f"Stock insuffisant dans le van {van.name} pour "
                            f"{ligne.produit.designation} : disponible {stock_van.quantity}, "
                            f"demandé {quantite_a_deduire}. Pour corriger : chargez le van "
                            f"(transfert de stock depuis le dépôt) ou livrez une quantité plus petite."
                        )

                    # Décrémenter le stock du van
                    stock_van.quantity -= quantite_a_deduire
                    stock_van.save()

                    # Créer un mouvement de stock pour traçabilité
                    mouvement = StockMove.objects.create(
                        produit=ligne.produit,
                        warehouse=van,
                        delta=-quantite_a_deduire,
                        source='VENTE',
                        ref_id=self.reference,
                        note=f'Livraison commande {self.reference} au client {self.client.nom}'
                    )
                    mouvements_crees.append(mouvement)

                    # Mettre à jour Produit.quantite (somme de tous les stocks hors vans)
                    # Verrouille la ligne produit pour éviter une perte de mise à jour si une
                    # édition concurrente (web, autre livraison) touche le même produit.
                    from django.db.models import Sum
                    produit_loc = Produit.objects.select_for_update().get(pk=ligne.produit_id)
                    total_stock = ProductStock.objects.filter(
                        produit=produit_loc,
                        warehouse__is_active=True
                    ).exclude(
                        warehouse__code__icontains='van'
                    ).aggregate(total=Sum('quantity'))['total'] or 0

                    produit_loc.quantite = total_stock
                    produit_loc.save(update_fields=['quantite'])

                # Marquer la commande comme livrée si ce n'est pas déjà fait
                if self.statut != 'delivered':
                    self.statut = 'delivered'
                    self.date_livraison_reelle = timezone.now()
                    self.save(update_fields=['statut', 'date_livraison_reelle'])

                return {
                    'success': True,
                    'message': f'Commande livrée et {len(mouvements_crees)} produit(s) déduit(s) du van {van.name}',
                    'mouvements': mouvements_crees
                }

        except Exception as e:
            return {
                'success': False,
                'message': f'Erreur lors de la déduction du stock: {str(e)}',
                'mouvements': []
            }


class LigneCommandeClient(models.Model):
    """Ligne de commande client"""
    commande = models.ForeignKey(CommandeClient, on_delete=models.CASCADE, related_name='lignes')
    produit = models.ForeignKey('Produit', on_delete=models.PROTECT)

    # Quantité et prix
    quantite = models.DecimalField(max_digits=10, decimal_places=2)
    prix_unitaire_ht = models.DecimalField(max_digits=10, decimal_places=2)
    taux_tva = models.DecimalField(max_digits=5, decimal_places=2, default=0)

    # Montants calculés
    montant_ht = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    montant_tva = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    montant_ttc = models.DecimalField(max_digits=10, decimal_places=2, default=0)

    # Historique des quantités (`quantite` reste la quantité actuelle, livrée une fois la commande livrée)
    quantite_commandee = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        help_text="Quantité commandée au départ, jamais modifiée (0 = produit ajouté après la commande)")
    quantite_avant_livraison = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        help_text="Quantité juste avant la livraison (après les modifications éventuelles)")
    quantite_livree = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        help_text="Quantité réellement livrée")

    # Métadonnées
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'distribution_ligne_commande_client'
        verbose_name = 'Ligne de commande'
        verbose_name_plural = 'Lignes de commande'

    def __str__(self):
        return f"{self.produit.designation} x {self.quantite}"

    def save(self, *args, **kwargs):
        """Calcule automatiquement les montants"""
        from decimal import Decimal

        # Nouvelle ligne : la quantité commandée est celle de départ (une ligne ajoutée après la
        # commande reçoit quantite_commandee=0 de la part de l'appelant)
        if self._state.adding and self.quantite_commandee is None:
            self.quantite_commandee = self.quantite

        # Calcul montant HT
        self.montant_ht = self.quantite * self.prix_unitaire_ht

        # Calcul TVA
        self.montant_tva = self.montant_ht * (self.taux_tva / Decimal('100'))

        # Calcul TTC
        self.montant_ttc = self.montant_ht + self.montant_tva

        super().save(*args, **kwargs)

        # NOTE: Ne pas appeler automatiquement calculer_totaux() ici
        # car cela cause des calculs multiples. La vue appelle explicitement
        # calculer_totaux() UNE SEULE FOIS après toutes les mises à jour.
        # self.commande.calculer_totaux()


class EncaissementCommande(models.Model):
    """Paiement (total ou partiel) d'une commande encaissé par le livreur.

    Avant, l'application gardait ces paiements sur le téléphone : ils n'arrivaient jamais
    au serveur. `app_id` (unique) rend l'envoi idempotent : un renvoi après timeout
    n'ajoute pas le montant une deuxième fois.
    """
    commande = models.ForeignKey(CommandeClient, on_delete=models.CASCADE,
                                 related_name='encaissements')
    app_id = models.CharField('ID application', max_length=200, unique=True)
    montant = models.DecimalField('Montant', max_digits=12, decimal_places=2)
    type_paiement = models.CharField('Type de paiement', max_length=20,
                                     choices=CommandeClient.TYPE_PAIEMENT_CHOICES,
                                     default='especes')
    date_paiement = models.DateTimeField('Date du paiement', default=timezone.now)
    # Tournée pendant laquelle l'argent a été reçu (caisse de la tournée)
    tournee = models.ForeignKey(TourneeMobile, on_delete=models.SET_NULL, null=True, blank=True,
                                related_name='encaissements_commandes')
    enregistre_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True,
                                       blank=True, related_name='encaissements_commandes')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Encaissement de commande'
        verbose_name_plural = 'Encaissements de commandes'
        ordering = ['-date_paiement']

    def __str__(self):
        return f'{self.montant} sur {self.commande.reference}'


class PaiementClient(models.Model):
    """Argent reçu d'un client sur son COMPTE (bouton « Encaisser » du compte client), réparti
    sur ses dettes de la plus ancienne à la plus récente (voir API/comptes_clients.py).

    Chaque part est enregistrée sur son document (EncaissementVente, EncaissementCommande,
    PaiementVente du PC, PaiementSolde) : ce sont ces parts qui comptent dans la caisse, sauf
    les parts sur des ventes du PC (`montant_ventes_pc`), comptées ici car PaiementVente n'a
    pas de tournée. `app_id` (unique) rend l'envoi du téléphone idempotent.
    """
    client = models.ForeignKey('Client', on_delete=models.CASCADE, related_name='paiements_compte')
    app_id = models.CharField('ID application', max_length=200, unique=True)
    montant = models.DecimalField('Montant', max_digits=12, decimal_places=2)
    mode_paiement = models.CharField('Mode de paiement', max_length=20, default='especes')
    date_paiement = models.DateTimeField('Date du paiement', default=timezone.now)
    tournee = models.ForeignKey(TourneeMobile, on_delete=models.SET_NULL, null=True, blank=True,
                                related_name='paiements_clients')
    repartition = models.JSONField('Répartition sur les dettes', default=list, blank=True)
    montant_ventes_pc = models.DecimalField('Part sur des ventes du PC', max_digits=12, decimal_places=2, default=0)
    enregistre_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True,
                                       related_name='paiements_clients')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Encaissement sur compte client'
        verbose_name_plural = 'Encaissements sur comptes clients'
        ordering = ['-date_paiement']

    def __str__(self):
        return f'{self.montant} - {self.client}'


class EncaissementVente(models.Model):
    """Règlement (total ou partiel) du crédit d'une vente faite sur le téléphone.

    Avant, ces règlements (écran Encaissement de l'app) n'étaient jamais envoyés au serveur :
    le crédit réapparaissait à la synchro suivante et pouvait être encaissé deux fois.
    `app_id` (unique) rend l'envoi idempotent.
    """
    vente = models.ForeignKey(VenteTourneeMobile, on_delete=models.CASCADE, related_name='encaissements')
    app_id = models.CharField('ID application', max_length=200, unique=True)
    montant = models.DecimalField('Montant', max_digits=12, decimal_places=2)
    type_paiement = models.CharField('Type de paiement', max_length=20, default='especes')
    date_paiement = models.DateTimeField('Date du paiement', default=timezone.now)
    tournee = models.ForeignKey(TourneeMobile, on_delete=models.SET_NULL, null=True, blank=True,
                                related_name='encaissements_ventes')
    enregistre_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True,
                                       related_name='encaissements_ventes')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Encaissement de crédit de vente'
        verbose_name_plural = 'Encaissements de crédits de ventes'
        ordering = ['-date_paiement']

    def __str__(self):
        return f'{self.montant} sur {self.vente.numero_vente}'


###########################
# Planning Hebdomadaire   #
###########################

class PlanningHebdomadaire(models.Model):
    """
    Planning hebdomadaire des tournées pour un livreur.
    Permet de programmer les tournées récurrentes par jour de la semaine.
    """
    JOURS_SEMAINE_CHOICES = [
        (1, 'Lundi'),
        (2, 'Mardi'),
        (3, 'Mercredi'),
        (4, 'Jeudi'),
        (5, 'Vendredi'),
        (6, 'Samedi'),
        (7, 'Dimanche'),
    ]

    # Relations
    company = models.ForeignKey('Company', on_delete=models.CASCADE, related_name='plannings_hebdo',
                               null=True, blank=True,
                               help_text='Entreprise à laquelle appartient ce planning')
    livreur = models.ForeignKey(LivreurDistribution, on_delete=models.CASCADE, related_name='plannings_hebdo')

    # Configuration
    jour_semaine = models.PositiveSmallIntegerField('Jour de la semaine', choices=JOURS_SEMAINE_CHOICES,
                                                     help_text='1=Lundi, 7=Dimanche')
    code_prix = models.ForeignKey('CodePrix', on_delete=models.SET_NULL, null=True, blank=True,
                                  related_name='plannings_hebdo',
                                  help_text='Code prix à appliquer pour cette tournée')
    # Secteurs visités ce jour-là : tous les clients de ces secteurs font partie des clients
    # du jour (en plus des clients choisis un par un dans ClientLivreurHebdo).
    secteurs = models.ManyToManyField('Secteur', blank=True, related_name='plannings_hebdo',
                                      help_text='Secteurs visités ce jour de la semaine')
    clients_exclus = models.ManyToManyField('Client', blank=True, related_name='plannings_exclus',
                                            help_text="Clients de ces secteurs à ne PAS visiter ce jour-là")

    # Planning actif
    is_active = models.BooleanField('Actif', default=True,
                                    help_text='Si inactif, les tournées ne seront pas générées automatiquement')

    # Date de début et fin (optionnel)
    date_debut = models.DateField('Date de début', null=True, blank=True,
                                  help_text='Date à partir de laquelle le planning s\'applique')
    date_fin = models.DateField('Date de fin', null=True, blank=True,
                               help_text='Date jusqu\'à laquelle le planning s\'applique')

    # Notes
    notes = models.TextField('Notes', blank=True)

    # Métadonnées
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True,
                                  related_name='plannings_hebdo_crees')

    class Meta:
        verbose_name = 'Planning hebdomadaire'
        verbose_name_plural = 'Plannings hebdomadaires'
        ordering = ['livreur', 'jour_semaine']
        unique_together = [['livreur', 'jour_semaine', 'company']]
        indexes = [
            models.Index(fields=['livreur', 'jour_semaine']),
            models.Index(fields=['company', 'is_active']),
        ]

    def __str__(self):
        jour_name = dict(self.JOURS_SEMAINE_CHOICES)[self.jour_semaine]
        return f"{self.livreur.nom} - {jour_name}"

    def clean(self):
        # Vérifier que date_fin >= date_debut
        if self.date_debut and self.date_fin and self.date_fin < self.date_debut:
            raise ValidationError('La date de fin doit être postérieure à la date de début.')

    def est_valide_pour_date(self, date):
        """Vérifie si ce planning est valide pour une date donnée"""
        if not self.is_active:
            return False

        # Vérifier le jour de la semaine (1=Lundi, 7=Dimanche)
        if date.isoweekday() != self.jour_semaine:
            return False

        # Vérifier la plage de dates
        if self.date_debut and date < self.date_debut:
            return False
        if self.date_fin and date > self.date_fin:
            return False

        return True

    def generer_tournee_pour_date(self, date, clients_list=None):
        """
        Génère une tournée réelle (TourneeMobile) basée sur ce planning pour une date donnée.

        Args:
            date: Date pour laquelle générer la tournée
            clients_list: Liste optionnelle de clients à inclure dans la tournée

        Returns:
            TourneeMobile créée ou None si le planning n'est pas valide pour cette date
        """
        if not self.est_valide_pour_date(date):
            return None

        # Vérifier si une tournée existe déjà pour ce livreur à cette date
        existing = TourneeMobile.objects.filter(
            livreur=self.livreur,
            date_tournee=date,
            company=self.company
        ).first()

        if existing:
            # Retourner la tournée existante sans la modifier
            return existing

        # Créer une nouvelle tournée
        tournee = TourneeMobile.objects.create(
            company=self.company,
            livreur=self.livreur,
            date_tournee=date,
            statut='planifiee',
            code_prix=self.code_prix,
            notes=f"Générée depuis planning hebdomadaire: {self}"
        )

        # Si une liste de clients est fournie, créer les arrêts
        if clients_list:
            for idx, client in enumerate(clients_list, start=1):
                ArretTourneeMobile.objects.create(
                    company=self.company,
                    tournee=tournee,
                    client=client,
                    ordre_passage=idx,
                    statut='en_attente'
                )

        return tournee

    @classmethod
    def generer_tournees_pour_semaine(cls, date_debut_semaine, company=None):
        """
        Génère toutes les tournées planifiées pour une semaine donnée.

        Args:
            date_debut_semaine: Date du lundi de la semaine à générer
            company: Company optionnelle pour filtrer

        Returns:
            Liste des tournées créées
        """
        from datetime import timedelta

        tournees_creees = []

        # Récupérer tous les plannings actifs
        plannings = cls.objects.filter(is_active=True)
        if company:
            plannings = plannings.filter(company=company)

        # Pour chaque jour de la semaine (0-6 pour lundi-dimanche)
        for jour_offset in range(7):
            date = date_debut_semaine + timedelta(days=jour_offset)
            jour_semaine = date.isoweekday()  # 1=Lundi, 7=Dimanche

            # Trouver les plannings pour ce jour
            plannings_jour = plannings.filter(jour_semaine=jour_semaine)

            for planning in plannings_jour:
                tournee = planning.generer_tournee_pour_date(date)
                if tournee:
                    tournees_creees.append(tournee)

        return tournees_creees


class ClientLivreurHebdo(models.Model):
    """
    Configuration hebdomadaire de l'association Client-Livreur.
    Permet de définir quel livreur dessert quel client pour chaque jour de la semaine.
    """
    JOURS_SEMAINE_CHOICES = [
        (1, 'Lundi'),
        (2, 'Mardi'),
        (3, 'Mercredi'),
        (4, 'Jeudi'),
        (5, 'Vendredi'),
        (6, 'Samedi'),
        (7, 'Dimanche'),
    ]

    # Relations
    company = models.ForeignKey('Company', on_delete=models.CASCADE,
                               related_name='clients_livreurs_hebdo',
                               null=True, blank=True,
                               help_text='Entreprise à laquelle appartient cette configuration')
    client = models.ForeignKey('Client', on_delete=models.CASCADE,
                               related_name='livreurs_hebdo')
    livreur = models.ForeignKey(LivreurDistribution, on_delete=models.CASCADE,
                                related_name='clients_hebdo')

    # Configuration
    jour_semaine = models.PositiveSmallIntegerField('Jour de la semaine',
                                                     choices=JOURS_SEMAINE_CHOICES,
                                                     help_text='1=Lundi, 7=Dimanche')

    # Ordre de passage (optionnel)
    ordre_passage = models.PositiveIntegerField('Ordre de passage',
                                               null=True, blank=True,
                                               help_text='Ordre de visite du client dans la tournée')

    # Planning actif
    is_active = models.BooleanField('Actif', default=True,
                                    help_text='Si inactif, cette configuration ne sera pas utilisée')

    # Période de validité (optionnel)
    date_debut = models.DateField('Date de début', null=True, blank=True,
                                  help_text='Date à partir de laquelle cette configuration s\'applique')
    date_fin = models.DateField('Date de fin', null=True, blank=True,
                               help_text='Date jusqu\'à laquelle cette configuration s\'applique')

    # Notes
    notes = models.TextField('Notes', blank=True)

    # Métadonnées
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True,
                                  related_name='configs_clients_livreurs_creees')

    class Meta:
        verbose_name = 'Configuration Client-Livreur Hebdomadaire'
        verbose_name_plural = 'Configurations Clients-Livreurs Hebdomadaires'
        ordering = ['livreur', 'jour_semaine', 'ordre_passage']
        unique_together = [['client', 'jour_semaine', 'company']]
        indexes = [
            models.Index(fields=['livreur', 'jour_semaine', 'is_active']),
            models.Index(fields=['client', 'jour_semaine']),
            models.Index(fields=['company', 'is_active']),
        ]

    def __str__(self):
        jour_name = dict(self.JOURS_SEMAINE_CHOICES)[self.jour_semaine]
        return f"{self.client.nom} -> {self.livreur.nom} ({jour_name})"

    def clean(self):
        # Vérifier que date_fin >= date_debut
        if self.date_debut and self.date_fin and self.date_fin < self.date_debut:
            raise ValidationError('La date de fin doit être postérieure à la date de début.')

    def est_valide_pour_date(self, date):
        """Vérifie si cette configuration est valide pour une date donnée"""
        if not self.is_active:
            return False

        # Vérifier le jour de la semaine
        if date.isoweekday() != self.jour_semaine:
            return False

        # Vérifier la plage de dates
        if self.date_debut and date < self.date_debut:
            return False
        if self.date_fin and date > self.date_fin:
            return False

        return True

    @classmethod
    def get_clients_for_livreur(cls, livreur, jour_semaine, company=None, date=None):
        """
        Récupère tous les clients assignés à un livreur pour un jour donné.

        Args:
            livreur: Instance de LivreurDistribution
            jour_semaine: Numéro du jour (1-7)
            company: Company optionnelle pour filtrer
            date: Date optionnelle pour vérifier la validité

        Returns:
            QuerySet des configurations clients-livreurs
        """
        configs = cls.objects.filter(
            livreur=livreur,
            jour_semaine=jour_semaine,
            is_active=True
        )

        if company:
            configs = configs.filter(company=company)

        # Filtrer par date si fournie
        if date:
            configs = [c for c in configs if c.est_valide_pour_date(date)]

        return configs

    @classmethod
    def get_livreur_for_client(cls, client, jour_semaine, company=None):
        """
        Récupère le livreur assigné à un client pour un jour donné.

        Args:
            client: Instance de Client
            jour_semaine: Numéro du jour (1-7)
            company: Company optionnelle pour filtrer

        Returns:
            Instance de LivreurDistribution ou None
        """
        config = cls.objects.filter(
            client=client,
            jour_semaine=jour_semaine,
            is_active=True
        )

        if company:
            config = config.filter(company=company)

        config = config.first()
        return config.livreur if config else None


#####################
# Visites Clients   #
#####################

class VisiteClient(models.Model):
    """
    Enregistrement d'une visite d'un client par un livreur.
    Permet de tracker quels clients ont été visités durant une journée.
    """
    # Relations
    company = models.ForeignKey('Company', on_delete=models.CASCADE, related_name='visites_clients',
                               null=True, blank=True,
                               help_text='Entreprise à laquelle appartient cette visite')
    client = models.ForeignKey('Client', on_delete=models.CASCADE, related_name='visites')
    livreur = models.ForeignKey(LivreurDistribution, on_delete=models.CASCADE, related_name='visites_effectuees')
    tournee = models.ForeignKey(TourneeMobile, on_delete=models.SET_NULL, null=True, blank=True,
                                related_name='visites',
                                help_text='Tournée durant laquelle la visite a été effectuée')

    # Informations de visite
    date_visite = models.DateField('Date de visite', default=timezone.now)
    heure_visite = models.DateTimeField('Heure de visite', default=timezone.now)

    # Géolocalisation au moment de la visite
    latitude = models.DecimalField('Latitude', max_digits=10, decimal_places=7, null=True, blank=True)
    longitude = models.DecimalField('Longitude', max_digits=10, decimal_places=7, null=True, blank=True)

    # Résultat de la visite
    RESULTAT_CHOICES = [
        ('vente', 'Vente effectuée'),
        ('commande', 'Commande prise'),
        ('absent', 'Client absent'),
        ('ferme', 'Établissement fermé'),
        ('refuse', 'Client a refusé'),
        ('autre', 'Autre'),
    ]
    resultat = models.CharField('Résultat', max_length=20, choices=RESULTAT_CHOICES, default='vente')

    # Notes
    notes = models.TextField('Notes', blank=True)

    # Synchronisation depuis l'app mobile
    app_id = models.CharField('ID App Mobile', max_length=200, unique=True, null=True, blank=True,
                              help_text='ID unique depuis l\'app mobile pour éviter les doublons')
    synced_at = models.DateTimeField('Date synchronisation', null=True, blank=True)

    # Métadonnées
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'distribution_visite_client'
        verbose_name = 'Visite client'
        verbose_name_plural = 'Visites clients'
        ordering = ['-date_visite', '-heure_visite']
        indexes = [
            models.Index(fields=['company', 'date_visite']),
            models.Index(fields=['livreur', 'date_visite']),
            models.Index(fields=['client', 'date_visite']),
            models.Index(fields=['app_id']),
        ]

    def __str__(self):
        return f"Visite {self.client.nom} par {self.livreur.nom} le {self.date_visite}"

    @classmethod
    def clients_visites_aujourd_hui(cls, livreur, company=None):
        """Retourne les clients visités aujourd'hui par un livreur"""
        from datetime import date
        qs = cls.objects.filter(livreur=livreur, date_visite=date.today())
        if company:
            qs = qs.filter(company=company)
        return qs

    @classmethod
    def stats_visites_jour(cls, date_jour, company=None, livreur=None):
        """Statistiques des visites pour un jour donné"""
        qs = cls.objects.filter(date_visite=date_jour)
        if company:
            qs = qs.filter(company=company)
        if livreur:
            qs = qs.filter(livreur=livreur)

        return {
            'total_visites': qs.count(),
            'ventes': qs.filter(resultat='vente').count(),
            'commandes': qs.filter(resultat='commande').count(),
            'absents': qs.filter(resultat='absent').count(),
            'refuses': qs.filter(resultat='refuse').count(),
        }


# ==========================================
# OBJECTIFS MENSUELS DES VENDEURS
# ==========================================

class ObjectifVendeur(models.Model):
    """
    Objectif mensuel de chiffre d'affaires d'un vendeur (livreur), sur un perimetre :
    - 'entrepot'  : CA des produits rattaches a un entrepot / gamme (Produit.entrepot_rattachement)
    - 'categorie' : CA des produits d'un type de produit (categorie et ses sous-categories)
    Un vendeur a typiquement deux objectifs distincts par mois, chacun avec son propre
    taux de reussite. Le CA realise = lignes de ventes de tournee + lignes de commandes
    prises (hors annulees), en montant TTC, du vendeur sur le mois, filtrees sur le
    perimetre. Les deux canaux sont comptes pour tous : un prevendeur realise son CA
    par des commandes, un livreur par des ventes de tournee. Livrer une commande ne
    cree pas de vente, il n'y a donc pas de double comptage.
    """
    TYPE_PERIMETRE_CHOICES = [
        ('entrepot', 'Entrepôt / gamme'),
        ('categorie', 'Type de produit'),
    ]
    MOIS_CHOICES = [(i, m) for i, m in enumerate(
        ['Janvier', 'Février', 'Mars', 'Avril', 'Mai', 'Juin', 'Juillet', 'Août',
         'Septembre', 'Octobre', 'Novembre', 'Décembre'], start=1)]

    livreur = models.ForeignKey(LivreurDistribution, on_delete=models.CASCADE, related_name='objectifs',
                                verbose_name='Vendeur')
    annee = models.PositiveSmallIntegerField('Année')
    mois = models.PositiveSmallIntegerField('Mois', choices=MOIS_CHOICES)
    type_perimetre = models.CharField('Périmètre', max_length=20, choices=TYPE_PERIMETRE_CHOICES)
    entrepot = models.ForeignKey('Warehouse', on_delete=models.CASCADE, null=True, blank=True,
                                 related_name='objectifs_vendeurs', verbose_name='Entrepôt / gamme')
    categorie = models.ForeignKey('Categorie', on_delete=models.CASCADE, null=True, blank=True,
                                  related_name='objectifs_vendeurs', verbose_name='Type de produit')
    montant_objectif = models.DecimalField('Objectif de CA (TTC)', max_digits=12, decimal_places=2)
    note = models.CharField('Note', max_length=255, blank=True)

    company = models.ForeignKey('Company', on_delete=models.CASCADE, related_name='objectifs_vendeurs',
                                null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Objectif vendeur'
        verbose_name_plural = 'Objectifs vendeurs'
        ordering = ['-annee', '-mois', 'livreur__nom', 'type_perimetre']
        constraints = [
            # NB: une contrainte unique incluant les deux FK nullables serait inoperante
            # (NULL n'est jamais egal a NULL) -> une contrainte par type de perimetre.
            models.UniqueConstraint(
                fields=['livreur', 'annee', 'mois', 'entrepot'],
                condition=models.Q(type_perimetre='entrepot'),
                name='objectif_vendeur_unique_entrepot_mois',
            ),
            models.UniqueConstraint(
                fields=['livreur', 'annee', 'mois', 'categorie'],
                condition=models.Q(type_perimetre='categorie'),
                name='objectif_vendeur_unique_categorie_mois',
            ),
            models.CheckConstraint(check=models.Q(mois__gte=1, mois__lte=12), name='objectif_vendeur_mois_valide'),
            models.CheckConstraint(check=models.Q(montant_objectif__gte=0), name='objectif_vendeur_montant_positif'),
        ]

    def __str__(self):
        return f"{self.livreur.nom} - {self.get_mois_display()} {self.annee} - {self.perimetre_label}: {self.montant_objectif}"

    @property
    def perimetre_label(self):
        if self.type_perimetre == 'entrepot':
            return f"Entrepôt {self.entrepot.name}" if self.entrepot_id else 'Entrepôt (non défini)'
        if self.categorie_id:
            path = self.categorie.get_full_path() if hasattr(self.categorie, 'get_full_path') else self.categorie.nom
            return f"Type {path}"
        return 'Type de produit (non défini)'

    def clean(self):
        if self.type_perimetre == 'entrepot':
            if not self.entrepot_id:
                raise ValidationError({'entrepot': "Choisissez l'entrepôt / gamme de l'objectif."})
            self.categorie = None
        elif self.type_perimetre == 'categorie':
            if not self.categorie_id:
                raise ValidationError({'categorie': "Choisissez le type de produit de l'objectif."})
            self.entrepot = None
        if self.mois and not 1 <= self.mois <= 12:
            raise ValidationError({'mois': 'Le mois doit être compris entre 1 et 12.'})

    def _filtrer_perimetre(self, qs):
        """Restreint des lignes (vente ou commande) aux produits du perimetre."""
        if self.type_perimetre == 'entrepot':
            return qs.filter(produit__entrepot_rattachement=self.entrepot)
        ids = [self.categorie_id] + [c.id for c in self.categorie.get_all_children()] if self.categorie_id else []
        return qs.filter(produit__categorie_id__in=ids)

    def lignes_ventes(self):
        """Lignes de ventes de tournee du vendeur sur le mois, filtrees sur le perimetre."""
        return self._filtrer_perimetre(LigneVenteTourneeMobile.objects.filter(
            vente__tournee__livreur=self.livreur,
            vente__date_vente__year=self.annee,
            vente__date_vente__month=self.mois,
        ))

    def lignes_commandes(self):
        """Lignes des commandes prises par le vendeur sur le mois (hors annulees)."""
        from API.indicateurs import q_commandes_du_vendeur
        # Commandes PASSEES par le vendeur (meme affectees depuis a un livreur)
        return self._filtrer_perimetre(LigneCommandeClient.objects.filter(
            q_commandes_du_vendeur(self.livreur_id, prefixe='commande__'),
            commande__date_commande__year=self.annee,
            commande__date_commande__month=self.mois,
        ).exclude(commande__statut='cancelled'))

    def calculer_ca_ventes(self):
        return self.lignes_ventes().aggregate(total=models.Sum('montant_ttc'))['total'] or Decimal('0')

    def calculer_ca_commandes(self):
        return self.lignes_commandes().aggregate(total=models.Sum('montant_ttc'))['total'] or Decimal('0')

    def calculer_ca_realise(self):
        return self.calculer_ca_ventes() + self.calculer_ca_commandes()

    @staticmethod
    def calculer_taux(ca_realise, montant_objectif):
        """Taux de reussite en % (None si l'objectif est nul)."""
        if not montant_objectif or montant_objectif <= 0:
            return None
        return round(float(ca_realise) / float(montant_objectif) * 100, 1)

    def get_suivi(self):
        """Dictionnaire pret a afficher : CA realise, reste, taux, atteint."""
        ca = self.calculer_ca_realise()
        taux = self.calculer_taux(ca, self.montant_objectif)
        return {
            'ca_realise': ca,
            'reste': max(Decimal('0'), (self.montant_objectif or Decimal('0')) - ca),
            'taux_reussite': taux,
            'atteint': taux is not None and taux >= 100,
        }


# Synchronisation automatique des arrêts des tournées à venir quand l'affectation des
# clients d'un livreur change (planning hebdomadaire ou clients assignés).
from .distribution_prix_stock import connecter_signaux as _connecter_signaux_arrets  # noqa: E402
_connecter_signaux_arrets()
