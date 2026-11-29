"""Appli livreur web et écran Tournées :
- un livreur ne voit / ne modifie que les arrêts de ses tournées ;
- livrer / échec d'un arrêt par l'API distribution (adresses utilisées par l'appli web) ;
- « Terminer » renvoie le taux de réussite (avant : « undefined% »)."""
from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from .models import Client
from .distribution_models import ArretTourneeMobile, LivreurDistribution, TourneeMobile


class ArretsLivreurWebTests(TestCase):
    def setUp(self):
        self.u1 = User.objects.create_user('liv1', password='x')
        self.u2 = User.objects.create_user('liv2', password='x')
        self.l1 = LivreurDistribution.objects.create(matricule='L1', nom='Un', telephone='0', user=self.u1)
        self.l2 = LivreurDistribution.objects.create(matricule='L2', nom='Deux', telephone='0', user=self.u2)
        self.c = Client.objects.create(nom='Client', prenom='A', telephone='0', adresse='Rue')
        jour = timezone.localdate()
        self.t1 = TourneeMobile.objects.create(livreur=self.l1, date_tournee=jour, numero_tournee='T1', statut='en_cours')
        self.t2 = TourneeMobile.objects.create(livreur=self.l2, date_tournee=jour, numero_tournee='T2', statut='en_cours')
        self.a1 = ArretTourneeMobile.objects.create(tournee=self.t1, client=self.c, ordre_passage=1)
        self.a1b = ArretTourneeMobile.objects.create(tournee=self.t1, client=self.c, ordre_passage=2)
        self.a2 = ArretTourneeMobile.objects.create(tournee=self.t2, client=self.c, ordre_passage=1)

    def api(self, user):
        a = APIClient(); a.force_authenticate(user); return a

    def test_livreur_ne_voit_que_ses_arrets(self):
        r = self.api(self.u1).get('/API/distribution/arrets/')
        data = r.json(); data = data if isinstance(data, list) else data.get('results', [])
        self.assertEqual({x['id'] for x in data}, {self.a1.id, self.a1b.id})
        r = self.api(self.u1).get(f'/API/distribution/arrets/?tournee={self.t2.id}')
        data = r.json(); data = data if isinstance(data, list) else data.get('results', [])
        self.assertEqual(data, [])

    def test_livreur_ne_peut_pas_livrer_l_arret_d_un_autre(self):
        r = self.api(self.u1).post(f'/API/distribution/arrets/{self.a2.id}/livrer/', {}, format='json')
        self.assertEqual(r.status_code, 404)
        self.a2.refresh_from_db(); self.assertEqual(self.a2.statut, 'en_attente')

    def test_livrer_echec_puis_terminer_avec_taux(self):
        api = self.api(self.u1)
        r = api.post(f'/API/distribution/arrets/{self.a1.id}/livrer/', {'nom_receptionnaire': 'Ali', 'notes': 'ok'}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        r = api.post(f'/API/distribution/arrets/{self.a1b.id}/echec/', {'motif_echec': 'Client absent'}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        self.a1.refresh_from_db(); self.a1b.refresh_from_db()
        self.assertEqual((self.a1.statut, self.a1.nom_receptionnaire), ('livre', 'Ali'))
        self.assertEqual((self.a1b.statut, self.a1b.motif_echec), ('echec', 'Client absent'))
        admin = User.objects.create_user('gerant', password='x', is_staff=True, is_superuser=True)
        r = self.api(admin).post(f'/API/tournees/{self.t1.id}/terminer/', {}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(float(r.json()['taux_reussite']), 50.0)
