"""Optimisations des listes (écrans lents) : les réponses restent justes et ne mélangent pas les
entreprises.
- /API/ventes/?limit=N : N dernières ventes (avant : toutes) ;
- /API/distribution/commandes/?depuis= : en cours + depuis ce jour ; sans paramètre : inchangé ;
- /API/tournees/?depuis= et /API/distribution/arrets/?date_debut= ;
- /API/clients/ : nombre de requêtes constant (avant : 1 par client) ;
- /API/statistics/charts/ : entreprise de l'utilisateur seulement, mouvements de stock du jour."""
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework.test import APIClient

from .models import Categorie, Client, Company, Produit, StockMove, TypePrix, UserProfile, Vente, Warehouse
from .distribution_models import (ArretTourneeMobile, CommandeClient, LivreurDistribution, TourneeMobile)


class PerformancesListesTests(TestCase):
    def setUp(self):
        self.a = Company.objects.create(name='A', code='A')
        self.b = Company.objects.create(name='B', code='B')
        self.user = User.objects.create_user('gerant', password='x', is_staff=True)
        UserProfile.objects.update_or_create(user=self.user, defaults={'company': self.a})
        self.api = APIClient(); self.api.force_authenticate(self.user)
        self.wh = Warehouse.objects.create(name='Dépôt', code='DEP', company=self.a)
        cat = Categorie.objects.create(nom='C', company=self.a)
        self.prod = Produit.objects.create(reference='P', code_barre='P', designation='Prod', prixU=Decimal('10'),
                                           categorie=cat, company=self.a)
        catb = Categorie.objects.create(nom='CB', company=self.b)
        self.prod_b = Produit.objects.create(reference='PB', code_barre='PB', designation='Prod B', prixU=Decimal('10'),
                                             categorie=catb, company=self.b)
        self.client_a = Client.objects.create(nom='Client A', company=self.a)
        self.client_b = Client.objects.create(nom='Client B', company=self.b)

    @staticmethod
    def liste(r):
        d = r.json()
        return d if isinstance(d, list) else d.get('results', [])

    def test_ventes_limit(self):
        for i in range(8):
            v = Vente.objects.create(client=self.client_a, statut='completed', warehouse=self.wh, company=self.a, numero=f'V-{i}')
            Vente.objects.filter(pk=v.pk).update(date_vente=timezone.now() - timedelta(days=i))
        r = self.api.get('/API/ventes/?ordering=-date_vente&limit=5')
        self.assertEqual(r.status_code, 200)
        data = self.liste(r)
        self.assertEqual(len(data), 5)
        dates = [x['date_vente'] for x in data]
        self.assertEqual(dates, sorted(dates, reverse=True))
        self.assertEqual(len(self.liste(self.api.get('/API/ventes/'))), 8)   # sans limit : inchangé

    def _commande(self, ref, statut, jours):
        if not hasattr(self, 'liv'):
            self.liv = LivreurDistribution.objects.create(matricule='LC', nom='Liv C', telephone='0')
        c = CommandeClient.objects.create(client=self.client_a, livreur=self.liv, reference=ref, statut=statut, company=self.a)
        CommandeClient.objects.filter(pk=c.pk).update(date_commande=timezone.now() - timedelta(days=jours))
        return c

    def test_commandes_depuis(self):
        self._commande('R-RECENTE', 'delivered', 3)
        self._commande('R-VIEILLE-LIVREE', 'delivered', 90)
        self._commande('R-VIEILLE-ENCOURS', 'pending', 90)
        depuis = (timezone.localdate() - timedelta(days=30)).isoformat()
        refs = {c['reference'] for c in self.liste(self.api.get(f'/API/distribution/commandes/?depuis={depuis}'))}
        self.assertEqual(refs, {'R-RECENTE', 'R-VIEILLE-ENCOURS'})
        refs_tout = {c['reference'] for c in self.liste(self.api.get('/API/distribution/commandes/'))}
        self.assertEqual(refs_tout, {'R-RECENTE', 'R-VIEILLE-LIVREE', 'R-VIEILLE-ENCOURS'})
        # Valeur invalide : ignorée, pas d'erreur
        self.assertEqual(self.api.get('/API/distribution/commandes/?depuis=xx').status_code, 200)

    def test_tournees_depuis_et_arrets_par_periode(self):
        liv = LivreurDistribution.objects.create(matricule='L1', nom='Liv', telephone='0')
        jour = timezone.localdate()
        t_rec = TourneeMobile.objects.create(livreur=liv, date_tournee=jour - timedelta(days=2), numero_tournee='T-REC', statut='terminee')
        t_old = TourneeMobile.objects.create(livreur=liv, date_tournee=jour - timedelta(days=90), numero_tournee='T-OLD', statut='terminee')
        t_plan = TourneeMobile.objects.create(livreur=liv, date_tournee=jour - timedelta(days=60), numero_tournee='T-PLAN', statut='planifiee')
        ArretTourneeMobile.objects.create(tournee=t_rec, client=self.client_a, ordre_passage=1)
        ArretTourneeMobile.objects.create(tournee=t_old, client=self.client_a, ordre_passage=1)
        depuis = (jour - timedelta(days=30)).isoformat()
        nums = {t['numero_tournee'] for t in self.liste(self.api.get(f'/API/tournees/?depuis={depuis}'))}
        self.assertIn('T-REC', nums); self.assertIn('T-PLAN', nums); self.assertNotIn('T-OLD', nums)
        arrets = self.liste(self.api.get(f'/API/distribution/arrets/?date_debut={depuis}'))
        self.assertEqual({a['tournee'] for a in arrets}, {t_rec.id})

    def test_clients_nombre_de_requetes_constant(self):
        tp = TypePrix.objects.create(code='GROS', libelle='Gros', company=self.a)
        for i in range(3):
            Client.objects.create(nom=f'C{i}', company=self.a, type_prix=tp)
        with CaptureQueriesContext(connection) as q3:
            self.api.get('/API/clients/?page_size=1000')
        for i in range(20):
            Client.objects.create(nom=f'D{i}', company=self.a, type_prix=tp)
        with CaptureQueriesContext(connection) as q23:
            r = self.api.get('/API/clients/?page_size=1000')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(q23.captured_queries), len(q3.captured_queries))

    def test_statistiques_entreprise_et_mouvements(self):
        Vente.objects.create(client=self.client_a, statut='completed', warehouse=self.wh, company=self.a, numero='SA', total_ttc=Decimal('100'))
        Vente.objects.create(client=self.client_b, statut='completed', company=self.b, numero='SB', total_ttc=Decimal('900'))
        StockMove.objects.create(produit=self.prod, warehouse=self.wh, delta=12)
        StockMove.objects.create(produit=self.prod, warehouse=self.wh, delta=-5)
        StockMove.objects.create(produit=self.prod_b, delta=1000)   # autre entreprise : ignoré
        d = self.api.get('/API/statistics/charts/').json()
        self.assertEqual(sum(m['ca'] for m in d['ventes_par_mois']), 100.0)
        aujourd_hui = d['mouvements_stock'][-1]
        self.assertEqual((aujourd_hui['entrees'], aujourd_hui['sorties']), (12, 5))
