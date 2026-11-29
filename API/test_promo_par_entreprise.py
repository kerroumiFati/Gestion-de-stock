"""Calcul du prix d'une vente : seules les promotions de l'entreprise du produit (ou sans
entreprise) s'appliquent. Avant : celles de toutes les entreprises."""
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from .models import Categorie, Company, Produit, Promotion, UserProfile


class PromoParEntrepriseTests(TestCase):
    def setUp(self):
        self.a = Company.objects.create(name='A', code='A')
        self.b = Company.objects.create(name='B', code='B')
        cat = Categorie.objects.create(nom='Cat', company=self.a)
        self.prod = Produit.objects.create(reference='P1', code_barre='P1', designation='Prod A', prixU=Decimal('100'), categorie=cat, company=self.a)
        u = User.objects.create_user('ga', password='x', is_staff=True)
        UserProfile.objects.update_or_create(user=u, defaults={'company': self.a})
        self.api = APIClient(); self.api.force_authenticate(u)

    def promo(self, company, pct):
        now = timezone.now()
        return Promotion.objects.create(nom=f'P{pct}', code=f'C{pct}', type_promotion='pourcentage',
                                        valeur_pourcentage=Decimal(pct), produit=self.prod, statut='active', company=company,
                                        date_debut=now - timedelta(days=1), date_fin=now + timedelta(days=5))

    def prix(self):
        r = self.api.post('/API/promotions/calculer_prix/', {'produit_id': self.prod.id, 'quantite': 1}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()

    def test_promo_autre_entreprise_ignoree(self):
        self.promo(self.b, 50)
        d = self.prix()
        self.assertFalse(d.get('promotion'), d)

    def test_promo_meme_entreprise_appliquee(self):
        self.promo(self.b, 50); self.promo(self.a, 20)
        d = self.prix()
        self.assertEqual((d.get('promotion') or {}).get('code'), 'C20', d)
