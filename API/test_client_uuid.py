"""Client créé hors connexion sur le téléphone : la réponse de création peut se perdre (délai
dépassé alors que le serveur l'a déjà créé). Le renvoi avec le même uuid doit renvoyer le client
existant, pas un refus 400 à chaque essai (les ventes de ce client restaient bloquées)."""
import uuid

from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from .models import Client, Company, UserProfile, Warehouse
from .distribution_models import LivreurDistribution


class ClientUuidIdempotentTests(TestCase):
    def setUp(self):
        co = Company.objects.create(name='Société A', code='A')
        van = Warehouse.objects.create(company=co, name='Van 1', code='VAN1')
        self.user = User.objects.create_user('liv1', password='x')
        LivreurDistribution.objects.create(matricule='L1', nom='Livreur', telephone='0', user=self.user, entrepot=van)
        self.api = APIClient()
        self.api.force_authenticate(self.user)
        self.donnees = {'uuid': str(uuid.uuid4()), 'nom': 'Nouveau', 'prenom': 'Client', 'telephone': '0550',
                        'adresse': 'Rue 1', 'app_id': 'client_123'}

    def test_renvoi_meme_uuid_renvoie_le_client_existant(self):
        r1 = self.api.post('/API/clients/', self.donnees, format='json')
        self.assertEqual(r1.status_code, 201, r1.content)
        r2 = self.api.post('/API/clients/', self.donnees, format='json')    # réponse 1 perdue → renvoi
        self.assertEqual(r2.status_code, 200, r2.content)
        self.assertEqual(r2.json()['id'], r1.json()['id'])
        self.assertEqual(Client.objects.filter(uuid=self.donnees['uuid']).count(), 1)

    def test_livreur_sans_profil_retrouve_son_client(self):
        """Entreprise venant du van (pas de profil) : le client existant est quand même retrouvé."""
        self.assertFalse(UserProfile.objects.filter(user=self.user).exists())
        r1 = self.api.post('/API/clients/', self.donnees, format='json')
        r2 = self.api.post('/API/clients/', self.donnees, format='json')
        self.assertEqual((r1.status_code, r2.status_code), (201, 200))

    def test_uuid_invalide_ou_absent_creation_normale(self):
        d = dict(self.donnees, uuid='pas-un-uuid')
        self.assertEqual(self.api.post('/API/clients/', d, format='json').status_code, 400)
        d = {k: v for k, v in self.donnees.items() if k != 'uuid'}
        self.assertEqual(self.api.post('/API/clients/', d, format='json').status_code, 201)
