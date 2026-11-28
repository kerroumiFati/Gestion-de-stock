"""Plusieurs entreprises sur le même serveur :
- « Comptes clients » ne renvoie que les clients de l'entreprise de l'utilisateur ;
- un livreur sans entreprise (ni par son van, ni par son compte) ne reçoit que les promotions
  partagées, pas celles de toutes les entreprises."""
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from .models import Categorie, Client, Company, ProductStock, Produit, Promotion, TypePrix, UserProfile, Warehouse
from .distribution_models import LivreurDistribution
from .distribution_prix_stock import TarifsMobile

BASE = '/API/distribution'


class ComptesClientsEntrepriseTests(TestCase):
    def test_seulement_les_clients_de_son_entreprise(self):
        a = Company.objects.create(name='A', code='A')
        b = Company.objects.create(name='B', code='B')
        ca = Client.objects.create(nom='Client A', prenom='', telephone='1', company=a)
        cb = Client.objects.create(nom='Client B', prenom='', telephone='2', company=b)
        u = User.objects.create_user('bureau_a', password='x')
        UserProfile.objects.update_or_create(user=u, defaults={'company': a})
        api = APIClient()
        api.login(username='bureau_a', password='x')     # session : le middleware pose l'entreprise
        r = api.get(f'{BASE}/comptes-clients/', {'clients': f'{ca.id},{cb.id}'})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual([c['client_id'] for c in r.json()], [ca.id])   # avant : les deux


class PromotionsSansEntrepriseTests(TestCase):
    def setUp(self):
        self.a = Company.objects.create(name='A', code='A')
        cat = Categorie.objects.create(nom='Boissons')
        self.eau = Produit.objects.create(reference='EAU', code_barre='EAU', designation='Eau', prixU=Decimal('100'), categorie=cat)
        TypePrix.objects.create(code='DETAIL', libelle='Détail', is_default=True)
        maintenant = timezone.now()
        Promotion.objects.create(code='PROMO-A', nom='Promo de A', type_promotion='pourcentage', valeur_pourcentage=Decimal('50'),
                                 company=self.a, statut='active', date_debut=maintenant - timedelta(days=1),
                                 date_fin=maintenant + timedelta(days=5))

    def test_sans_entreprise_pas_de_promotion_d_une_autre_entreprise(self):
        t = TarifsMobile(company=None, produits=[self.eau.id])
        self.assertEqual([p.code for p in t.promotions], [])              # avant : PROMO-A appliquée
        self.assertEqual([p.code for p in TarifsMobile(company=self.a.id, produits=[self.eau.id]).promotions], ['PROMO-A'])
        self.assertEqual([p.code for p in TarifsMobile(company=None, produits=[self.eau.id], tout_voir=True).promotions], ['PROMO-A'])

    def test_stock_van_livreur_sans_entreprise(self):
        van = Warehouse.objects.create(company=None, name='Van', code='VAN-X')
        ProductStock.objects.create(produit=self.eau, warehouse=van, quantity=10)
        u = User.objects.create_user('liv', password='x')
        liv = LivreurDistribution.objects.create(matricule='LX', nom='Liv', telephone='0', user=u, entrepot=van)
        api = APIClient(); api.force_authenticate(u)
        r = api.get(f'{BASE}/livreurs/{liv.id}/stock_van/')
        self.assertEqual(r.status_code, 200, r.content)
        detail = r.json()['stocks'][0]['prix_par_type']['DETAIL']
        self.assertFalse(detail['has_promotion'], detail)
