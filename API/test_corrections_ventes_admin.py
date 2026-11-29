"""Corrections trouvées par le test E2E « Ventes, Clients, Finances, Admin » :
- /users-admin/<id>/edit/ ne doit plus effacer le mot de passe ; utilisateur inexistant -> 404 ;
  un administrateur d'entreprise ne voit / modifie que les utilisateurs de son entreprise ;
- facture créée depuis un BL : montants nets (remise de la vente) ;
- import de produits : sans code-barres (NULL), savepoint par ligne, quantité dans un dépôt ;
- suppression d'un client avec des ventes -> 400 clair (pas 500) ;
- compteur d'utilisation des promotions + limites « Usage max » / « Usage par client » ;
- historique « Paiements » d'un client : tous ses paiements (ventes, commandes, compte).
"""
import io
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from .models import (BonLivraison, Categorie, Client, Company, Facture, LigneLivraison, LigneVente,
                     PaiementSolde, PaiementVente, ProductStock, Produit, Promotion, PromotionUsage,
                     StockMove, SystemConfig, UserProfile, Vente, Warehouse)


class _Base(TestCase):
    def setUp(self):
        self.societe = Company.objects.create(name='Société A', code='SA')
        self.admin = User.objects.create_user('gerant_a', password='Secret123!', is_staff=True)
        UserProfile.objects.create(user=self.admin, company=self.societe, role='admin')
        self.cat = Categorie.objects.create(nom='Boissons', company=self.societe)
        self.depot = Warehouse.objects.create(name='Dépôt', code='DEP', company=self.societe)
        cfg = SystemConfig.get_solo(self.societe)
        cfg.default_warehouse = self.depot
        cfg.save()
        self.client_ = Client.objects.create(nom='Client', prenom='Un', telephone='1', adresse='x',
                                             company=self.societe)
        self.api = APIClient()
        self.api.login(username='gerant_a', password='Secret123!')

    def produit(self, ref, prix='100', stock=0):
        p = Produit.objects.create(reference=ref, code_barre=ref, designation=ref, prixU=Decimal(prix),
                                   categorie=self.cat, company=self.societe)
        if stock:
            ProductStock.objects.create(produit=p, warehouse=self.depot, quantity=stock)
            p.quantite = stock
            p.save(update_fields=['quantite'])
        return p


class UtilisateursAdminTests(_Base):
    def setUp(self):
        super().setUp()
        self.employe = User.objects.create_user('employe', password='MotDePasse1!', first_name='Ali')
        UserProfile.objects.create(user=self.employe, company=self.societe)

    def test_modification_sans_mot_de_passe_garde_le_mot_de_passe(self):
        ancien = User.objects.get(pk=self.employe.pk).password
        self.client.login(username='gerant_a', password='Secret123!')
        r = self.client.post(f'/users-admin/{self.employe.pk}/edit/', {
            'username': 'employe', 'email': '', 'first_name': 'Karim', 'last_name': '',
            'is_active': 'on', 'password': ''})
        self.assertEqual(r.status_code, 302, getattr(r, 'content', b'')[:500])
        u = User.objects.get(pk=self.employe.pk)
        self.assertEqual(u.first_name, 'Karim')
        self.assertEqual(u.password, ancien)                 # avant : '' -> connexion impossible
        self.assertTrue(u.check_password('MotDePasse1!'))

    def test_modification_avec_nouveau_mot_de_passe(self):
        self.client.login(username='gerant_a', password='Secret123!')
        self.client.post(f'/users-admin/{self.employe.pk}/edit/', {
            'username': 'employe', 'first_name': 'Ali', 'is_active': 'on', 'password': 'Nouveau123!'})
        self.assertTrue(User.objects.get(pk=self.employe.pk).check_password('Nouveau123!'))

    def test_creation_hache_le_mot_de_passe(self):
        self.client.login(username='gerant_a', password='Secret123!')
        r = self.client.post('/users-admin/new/', {'username': 'nouveau', 'is_active': 'on', 'password': 'Bienvenue1!'})
        self.assertEqual(r.status_code, 302)
        u = User.objects.get(username='nouveau')
        self.assertNotEqual(u.password, 'Bienvenue1!')
        self.assertTrue(u.check_password('Bienvenue1!'))
        self.assertEqual(u.profile.company, self.societe)

    def test_utilisateur_inexistant_404(self):
        self.client.login(username='gerant_a', password='Secret123!')
        self.assertEqual(self.client.get('/users-admin/999999/edit/').status_code, 404)   # avant : 500

    def test_utilisateur_d_une_autre_entreprise_invisible(self):
        autre = Company.objects.create(name='B', code='SB')
        etranger = User.objects.create_user('etranger', password='x')
        UserProfile.objects.create(user=etranger, company=autre)
        self.client.login(username='gerant_a', password='Secret123!')
        self.assertEqual(self.client.get(f'/users-admin/{etranger.pk}/edit/').status_code, 404)
        liste = self.client.get('/users-admin/')
        self.assertNotContains(liste, 'etranger')
        self.assertContains(liste, 'employe')
        # le superutilisateur voit tout
        User.objects.create_superuser('root', password='Root123!')
        self.client.login(username='root', password='Root123!')
        self.assertEqual(self.client.get(f'/users-admin/{etranger.pk}/edit/').status_code, 200)

    def test_admin_sans_entreprise_garde_l_acces(self):
        legacy = User.objects.create_user('legacy', password='Legacy123!', is_staff=True)
        self.client.login(username='legacy', password='Legacy123!')
        self.assertEqual(self.client.get(f'/users-admin/{self.employe.pk}/edit/').status_code, 200)


class FactureDepuisBLTests(_Base):
    def test_facture_reprend_la_remise_de_la_vente(self):
        p1 = self.produit('P1', '73')
        vente = Vente.objects.create(numero='V1', client=self.client_, company=self.societe, statut='completed',
                                     remise_percent=Decimal('10'), warehouse=self.depot)
        LigneVente.objects.create(vente=vente, produit=p1, designation='P1', quantite=10, prixU_snapshot=Decimal('73'))
        vente.recompute_totals(); vente.save()
        self.assertEqual(vente.total_ttc, Decimal('657'))
        bl = BonLivraison.objects.create(numero='BL1', client=self.client_, company=self.societe, statut='validated')
        LigneLivraison.objects.create(bon=bl, produit=p1, quantite=10, prixU_snapshot=Decimal('73'))
        vente.bon_livraison = bl; vente.save(update_fields=['bon_livraison'])
        r = self.api.post('/API/factures/from_bl/', {'bon_livraison': bl.id, 'tva_rate': 19}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        f = Facture.objects.get(pk=r.json()['id'])
        self.assertEqual(f.total_ht, Decimal('657.00'))        # avant : 730
        self.assertEqual(f.total_tva, Decimal('124.83'))
        self.assertEqual(f.total_ttc, Decimal('781.83'))

    def test_facture_sans_remise_inchangee(self):
        p1 = self.produit('P1', '50')
        bl = BonLivraison.objects.create(numero='BL2', client=self.client_, company=self.societe, statut='validated')
        LigneLivraison.objects.create(bon=bl, produit=p1, quantite=3, prixU_snapshot=Decimal('50'))
        r = self.api.post('/API/factures/from_bl/', {'bon_livraison': bl.id}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(Facture.objects.get(pk=r.json()['id']).total_ht, Decimal('150.00'))


class ImportProduitsTests(_Base):
    ENTETE = 'reference,code_barre,designation,description,prixU,categorie,fournisseur,quantite,seuil_alerte,seuil_critique,unite_mesure\n'

    def importer(self, lignes):
        f = SimpleUploadedFile('p.csv', (self.ENTETE + lignes).encode('utf-8'), content_type='text/csv')
        r = self.api.post('/API/import/execute/', {'file': f, 'type': 'products'}, format='multipart')
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()

    def test_sans_code_barres_deux_produits(self):
        res = self.importer('N1,,Prod 1,,10,Boissons,,,,,piece\nN2,,Prod 2,,20,Boissons,,,,,piece\n')
        self.assertEqual(res['stats']['created'], 2, res)
        self.assertEqual(Produit.objects.filter(reference__in=['N1', 'N2']).count(), 2)
        self.assertTrue(all(p.code_barre is None for p in Produit.objects.filter(reference__in=['N1', 'N2'])))

    def test_une_ligne_en_erreur_n_annule_pas_les_autres(self):
        self.produit('EXIST')   # code-barres « EXIST » déjà pris
        res = self.importer('A1,EXIST,Doublon,,10,Boissons,,,,,piece\nA2,CB-A2,Bon,,10,Boissons,,,,,piece\n')
        self.assertEqual(res['stats']['created'], 1, res)
        self.assertEqual(res['stats']['skipped'], 1, res)
        self.assertTrue(Produit.objects.filter(reference='A2').exists())
        self.assertFalse(Produit.objects.filter(reference='A1').exists())
        msg = res['errors'][0]['message']
        self.assertIn('code-barres', msg)
        self.assertNotIn('UNIQUE', msg)

    def test_quantite_dans_le_depot_par_defaut(self):
        res = self.importer('Q1,CB-Q1,Prod Q,,10,Boissons,,10,,,piece\n')
        self.assertEqual(res['stats']['created'], 1, res)
        p = Produit.objects.get(reference='Q1')
        self.assertEqual(ProductStock.objects.get(produit=p, warehouse=self.depot).quantity, 10)
        self.assertEqual(p.quantite, 10)
        self.assertTrue(StockMove.objects.filter(produit=p, warehouse=self.depot, delta=10).exists())
        # ré-import avec 15 : total ajusté (+5 dans le dépôt)
        res = self.importer('Q1,CB-Q1,Prod Q,,10,Boissons,,15,,,piece\n')
        self.assertEqual(res['stats']['updated'], 1, res)
        p.refresh_from_db()
        self.assertEqual(p.quantite, 15)
        self.assertEqual(ProductStock.objects.get(produit=p, warehouse=self.depot).quantity, 15)

    def test_code_barres_vide_converti_en_null(self):
        p = self.produit('Z1')
        p.code_barre = '  '
        p.save()
        p.refresh_from_db()
        self.assertIsNone(p.code_barre)


class SuppressionClientTests(_Base):
    def test_client_avec_ventes_400(self):
        Vente.objects.create(numero='V9', client=self.client_, company=self.societe)
        r = self.api.delete(f'/API/clients/{self.client_.id}/')
        self.assertEqual(r.status_code, 400, r.content)          # avant : 500 (ProtectedError)
        self.assertIn('ne peut pas être supprimé', r.json()['detail'])
        self.assertTrue(Client.objects.filter(pk=self.client_.pk).exists())

    def test_client_sans_historique_supprime(self):
        c = Client.objects.create(nom='Vide', prenom='', telephone='2', adresse='x', company=self.societe)
        self.assertEqual(self.api.delete(f'/API/clients/{c.id}/').status_code, 204)


class HistoriquePaiementsClientTests(_Base):
    def test_tous_les_paiements(self):
        v = Vente.objects.create(numero='V-HP', client=self.client_, company=self.societe, statut='completed',
                                 total_ttc=Decimal('300'))
        PaiementVente.objects.create(vente=v, montant=Decimal('300'), moyen_paiement='cash')
        PaiementSolde.objects.create(client=self.client_, company=self.societe, montant=Decimal('50'),
                                     mode_paiement='especes', solde_avant=Decimal('-50'), solde_apres=Decimal('0'))
        r = self.api.get(f'/API/clients/{self.client_.id}/historique_paiements/')
        self.assertEqual(r.status_code, 200, r.content)
        d = r.json()
        self.assertEqual(d['total_paiements'], 2)                # avant : 1 (PaiementSolde seulement)
        types = {p['type']: p for p in d['paiements']}
        self.assertEqual(types['vente']['bon'], 'V-HP')
        self.assertEqual(types['vente']['montant'], 300.0)
        self.assertEqual(types['vente']['mode_paiement_display'], 'Espèces')
        self.assertIn('solde', types)


class UsagePromotionTests(_Base):
    def setUp(self):
        super().setUp()
        self.p = self.produit('PR', '160', stock=50)
        now = timezone.now()
        self.promo = Promotion.objects.create(
            code='P20', nom='Moins 20', type_promotion='pourcentage', valeur_pourcentage=Decimal('20'),
            produit=self.p, company=self.societe, statut='active', usage_maximum=2, usage_par_client=1,
            date_debut=now - timedelta(days=1), date_fin=now + timedelta(days=5))

    def vendre(self, client=None, statut='completed'):
        return self.api.post('/API/ventes/', {
            'client': (client or self.client_).id, 'statut': statut, 'type_paiement': 'cash',
            'lignes': [{'produit': self.p.id, 'designation': 'PR', 'quantite': 2, 'prixU_snapshot': '128.00',
                        'promotion': self.promo.id, 'prix_original': '160.00', 'remise_promo': '32.00'}]},
            format='json')

    def test_compteur_incremente_une_fois_par_vente(self):
        r = self.vendre()
        self.assertEqual(r.status_code, 201, r.content)
        self.promo.refresh_from_db()
        self.assertEqual(self.promo.usage_actuel, 1)            # avant : 0
        vente = Vente.objects.get(pk=r.json()['id'])
        u = PromotionUsage.objects.get(promotion=self.promo, vente=vente)
        self.assertEqual(u.montant_economise, Decimal('64.00'))
        # idempotent : un nouvel appel ne recompte pas
        self.assertEqual(vente.enregistrer_usage_promotions(), 0)
        self.promo.refresh_from_db()
        self.assertEqual(self.promo.usage_actuel, 1)

    def test_brouillon_puis_finalisation(self):
        r = self.vendre(statut='draft')
        self.assertEqual(r.status_code, 201, r.content)
        self.promo.refresh_from_db()
        self.assertEqual(self.promo.usage_actuel, 0)
        r2 = self.api.post(f"/API/ventes/{r.json()['id']}/complete/")
        self.assertEqual(r2.status_code, 200, r2.content)
        self.promo.refresh_from_db()
        self.assertEqual(self.promo.usage_actuel, 1)

    def test_usage_par_client_puis_usage_max(self):
        self.assertEqual(self.vendre().status_code, 201)
        # même client : « Usage par client » = 1 atteint
        r = self.vendre()
        self.assertEqual(r.status_code, 400, r.content)
        self.assertIn('déjà utilisé', str(r.json()))
        calc = self.api.post('/API/promotions/calculer_prix/', {'produit_id': self.p.id, 'quantite': 1,
                                                                'client_id': self.client_.id}, format='json').json()
        self.assertIsNone(calc['promotion'])
        # autre client : OK, puis « Usage max » = 2 atteint pour tout le monde
        c2 = Client.objects.create(nom='Deux', prenom='', telephone='3', adresse='x', company=self.societe)
        self.assertEqual(self.vendre(c2).status_code, 201)
        c3 = Client.objects.create(nom='Trois', prenom='', telephone='4', adresse='x', company=self.societe)
        r = self.vendre(c3)
        self.assertEqual(r.status_code, 400, r.content)
        self.assertIn('maximum', str(r.json()))
        calc = self.api.post('/API/promotions/calculer_prix/', {'produit_id': self.p.id, 'quantite': 1}, format='json').json()
        self.assertIsNone(calc['promotion'])
        from .distribution_prix_stock import TarifsMobile
        self.assertEqual(TarifsMobile(company=self.societe.id, produits=[self.p.id]).promotions, [])


class CodeBarresFormulaireProduitTests(_Base):
    def test_creation_sans_code_barres_refusee_mais_produit_importe_modifiable(self):
        r = self.api.post('/API/produits/', {'reference': 'F1', 'designation': 'F1', 'prixU': '10',
                                             'categorie': self.cat.id}, format='json')
        self.assertEqual(r.status_code, 400, r.content)
        self.assertIn('code_barre', r.json())
        importe = Produit.objects.create(reference='IMP', designation='Importé', prixU=Decimal('5'),
                                         categorie=self.cat, company=self.societe)
        self.assertIsNone(importe.code_barre)
        r = self.api.patch(f'/API/produits/{importe.id}/', {'prixU': '7', 'code_barre': ''}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        importe.refresh_from_db()
        self.assertEqual(importe.prixU, Decimal('7'))
        self.assertIsNone(importe.code_barre)
