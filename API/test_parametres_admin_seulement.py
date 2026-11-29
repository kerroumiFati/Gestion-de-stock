"""Paramètres de l'entreprise : lecture pour tout utilisateur connecté, modification réservée aux
administrateurs. Avant : n'importe quel compte connecté (même un livreur) pouvait les modifier."""
from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from .models import Company, SystemConfig, UserProfile
from .distribution_models import LivreurDistribution

URL = '/API/system-config/'


class ParametresAdminSeulementTests(TestCase):
    def setUp(self):
        self.co = Company.objects.create(name='Société A', code='A')

    def client_pour(self, username, staff=False, livreur=False):
        u = User.objects.create_user(username, password='x', is_staff=staff)
        UserProfile.objects.update_or_create(user=u, defaults={'company': self.co})
        if livreur:
            LivreurDistribution.objects.create(matricule=username.upper(), nom=username, telephone='0', user=u)
        api = APIClient(); api.force_authenticate(u)
        return api

    def test_simple_utilisateur_lit_mais_ne_modifie_pas(self):
        api = self.client_pour('employe')
        self.assertEqual(api.get(URL).status_code, 200)
        r = api.put(URL, {'ticket_company_name': 'Piratée'}, format='json')
        self.assertEqual(r.status_code, 403, r.content)
        self.assertNotEqual(SystemConfig.get_solo(self.co).ticket_company_name, 'Piratée')

    def test_livreur_meme_staff_ne_modifie_pas(self):
        api = self.client_pour('livreur1', staff=True, livreur=True)
        self.assertEqual(api.put(URL, {'ticket_company_name': 'Piratée'}, format='json').status_code, 403)

    def test_administrateur_modifie(self):
        api = self.client_pour('gerant', staff=True)
        r = api.put(URL, {'ticket_company_name': 'Ma Société'}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(SystemConfig.get_solo(self.co).ticket_company_name, 'Ma Société')
