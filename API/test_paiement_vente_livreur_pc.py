"""Paiement d'une vente du livreur saisi au bureau (page Ventes, bouton « Payer »).
Avant : envoyé aux paiements des ventes du bureau avec l'identifiant « mobile_12 » → erreur 500."""
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from .models import Client
from .distribution_models import LivreurDistribution, TourneeMobile, VenteTourneeMobile


class PaiementVenteLivreurDepuisLePCTests(TestCase):
    def setUp(self):
        self.client_c = Client.objects.create(nom='Client', prenom='T', telephone='0')
        liv = LivreurDistribution.objects.create(matricule='L1', nom='Livreur', telephone='0')
        t = TourneeMobile.objects.create(livreur=liv, date_tournee=timezone.localdate(), numero_tournee='T1', statut='en_cours')
        self.vente = VenteTourneeMobile.objects.create(tournee=t, client=self.client_c, numero_vente='VM-1',
                                                       type_paiement='credit', montant_total=Decimal('300'))
        self.api = APIClient()
        self.api.force_authenticate(User.objects.create_user('bureau', password='x', is_staff=True))

    def test_reglement_depuis_le_pc(self):
        r = self.api.post('/API/distribution/ventes/encaisser/', {'app_id': 'pc-1', 'vente': str(self.vente.id),
                          'montant': 200, 'type_paiement': 'especes', 'tournee': None}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        self.vente.refresh_from_db()
        self.assertEqual(self.vente.montant_paye, Decimal('200'))
        # Renvoi (double clic) : pas compté deux fois
        r = self.api.post('/API/distribution/ventes/encaisser/', {'app_id': 'pc-1', 'vente': str(self.vente.id),
                          'montant': 200, 'type_paiement': 'especes'}, format='json')
        self.assertEqual(r.status_code, 200)
        self.vente.refresh_from_db()
        self.assertEqual(self.vente.montant_paye, Decimal('200'))
        # Plus que le reste : refusé
        r = self.api.post('/API/distribution/ventes/encaisser/', {'app_id': 'pc-2', 'vente': str(self.vente.id),
                          'montant': 150, 'type_paiement': 'especes'}, format='json')
        self.assertEqual(r.status_code, 400)

    def test_ancien_chemin_refus_clair_et_non_500(self):
        r = self.api.post('/API/paiements-vente/', {'vente': f'mobile_{self.vente.id}', 'montant': 100,
                                                    'moyen_paiement': 'cash'}, format='json')
        self.assertEqual(r.status_code, 400, r.content)
        self.assertIn('Vente du livreur', r.json()['error'])
