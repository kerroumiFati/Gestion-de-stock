"""Chaque livreur / prévendeur ne voit que SES commandes et SES ventes ; une commande prise par le
prévendeur 1 puis affectée au bureau à un livreur reste dans la liste du prévendeur 1.

Connexions comme le téléphone : vrai jeton JWT (/API/token/)."""
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from .models import Categorie, Client, Company, ProductStock, Produit, UserProfile, Warehouse
from .distribution_models import CommandeClient, LivreurDistribution, TourneeMobile, VenteTourneeMobile

BASE = '/API/distribution'


class IsolementLivreursTests(TestCase):
    def setUp(self):
        self.co = Company.objects.create(name='Société A', code='A')
        cat = Categorie.objects.create(nom='Boissons')
        self.eau = Produit.objects.create(reference='EAU', code_barre='EAU', designation='Eau',
                                          prixU=Decimal('10'), categorie=cat, company=self.co)
        self.depot = Warehouse.objects.create(company=self.co, name='Dépôt', code='DEP')
        ProductStock.objects.create(produit=self.eau, warehouse=self.depot, quantity=100)
        self.client_c = Client.objects.create(nom='Client', prenom='Un', telephone='1', company=self.co)

        def livreur(username, matricule, van_code, staff=False):
            u = User.objects.create_user(username, password='Motdepasse1!', is_staff=staff)
            UserProfile.objects.update_or_create(user=u, defaults={'company': self.co})
            van = Warehouse.objects.create(company=self.co, name=f'Van {van_code}', code=f'VAN-{van_code}')
            ProductStock.objects.create(produit=self.eau, warehouse=van, quantity=50)
            return LivreurDistribution.objects.create(matricule=matricule, nom=username, telephone='0', user=u, entrepot=van)
        self.p1 = livreur('prev1', 'P1', '1')
        self.p2 = livreur('prev2', 'P2', '2', staff=True)     # même un compte « staff » sur le téléphone
        self.liv = livreur('livreur', 'L1', '3')
        self.bureau = APIClient()
        self.bureau.force_authenticate(User.objects.create_user('bureau', password='x', is_staff=True))
        UserProfile.objects.update_or_create(user=User.objects.get(username='bureau'), defaults={'company': self.co})

    def telephone(self, username):
        api = APIClient()
        r = api.post('/API/token/', {'username': username, 'password': 'Motdepasse1!'}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        api.credentials(HTTP_AUTHORIZATION=f"Bearer {r.json()['access']}")
        return api

    def commande(self, api, livreur, app_id):
        r = api.post(f'{BASE}/commandes/', {'app_id': app_id, 'client': self.client_c.id, 'livreur': livreur.id,
                                            'lignes': [{'produit': self.eau.id, 'quantite': 2, 'prix_unitaire_ht': 10}]},
                     format='json')
        self.assertIn(r.status_code, (200, 201), r.content)
        return CommandeClient.objects.get(app_id=app_id)

    @staticmethod
    def ids(r):
        d = r.json()
        return {c['id'] for c in (d if isinstance(d, list) else d.get('results', []))}

    def test_chacun_ses_commandes_et_affectation_garde_la_commande_chez_le_prevendeur(self):
        t1, t2, tl = self.telephone('prev1'), self.telephone('prev2'), self.telephone('livreur')
        c1 = self.commande(t1, self.p1, 'cmd-p1')
        c2 = self.commande(t2, self.p2, 'cmd-p2')

        # Chacun ne voit que la sienne, avec ou sans filtre
        self.assertEqual(self.ids(t1.get(f'{BASE}/commandes/')), {c1.id})
        self.assertEqual(self.ids(t2.get(f'{BASE}/commandes/')), {c2.id})
        self.assertEqual(self.ids(t2.get(f'{BASE}/commandes/', {'passee_par': self.p1.id})), set())   # avant : c1 visible
        self.assertEqual(t2.get(f'{BASE}/commandes/{c1.id}/').status_code, 404)
        self.assertEqual(self.ids(tl.get(f'{BASE}/commandes/')), set())

        # Le bureau voit tout
        self.assertTrue({c1.id, c2.id} <= self.ids(self.bureau.get(f'{BASE}/commandes/')))

        # Le bureau affecte la commande du prévendeur 1 au livreur (dépôt choisi)
        r = self.bureau.post(f'{BASE}/commandes/{c1.id}/affecter_livreur/',
                             {'livreur_id': self.liv.id, 'entrepot_source_id': self.depot.id}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        c1.refresh_from_db()
        self.assertEqual((c1.livreur_id, c1.passee_par_id), (self.liv.id, self.p1.id))

        # Le prévendeur 1 la garde dans « Mes commandes » (filtre utilisé par le téléphone)
        self.assertEqual(self.ids(t1.get(f'{BASE}/commandes/', {'passee_par': self.p1.id})), {c1.id})
        # Le livreur la voit dans « Commandes à livrer »
        self.assertEqual(self.ids(tl.get(f'{BASE}/commandes/', {'livreur': self.liv.id})), {c1.id})
        # Le prévendeur 2 ne la voit toujours pas ; le livreur ne voit pas celle du prévendeur 2
        self.assertNotIn(c1.id, self.ids(t2.get(f'{BASE}/commandes/')))
        self.assertNotIn(c2.id, self.ids(tl.get(f'{BASE}/commandes/')))

    def test_chacun_ses_ventes(self):
        from django.utils import timezone
        t1, t2 = self.telephone('prev1'), self.telephone('prev2')
        for liv, api, app_id in ((self.p1, t1, 'v-p1'), (self.p2, t2, 'v-p2')):
            TourneeMobile.objects.create(livreur=liv, date_tournee=timezone.localdate(), numero_tournee=f'T-{app_id}', statut='en_cours')
            r = api.post(f'{BASE}/ventes/', {'app_id': app_id, 'client': str(self.client_c.id), 'livreur': liv.id,
                                             'mode_paiement': 'especes', 'montant_total': 20, 'montant_paye': 20,
                                             'lignes_vente': [{'produit': self.eau.id, 'quantite': 2, 'prix_unitaire': 10, 'montant': 20}]},
                         format='json')
            self.assertIn(r.status_code, (200, 201), r.content)
        v1 = VenteTourneeMobile.objects.get(app_id='v-p1').id
        v2 = VenteTourneeMobile.objects.get(app_id='v-p2').id
        self.assertEqual(self.ids(t1.get(f'{BASE}/ventes/')), {v1})          # avant : les deux
        self.assertEqual(self.ids(t2.get(f'{BASE}/ventes/')), {v2})
        self.assertEqual(self.ids(t1.get(f'{BASE}/ventes/', {'livreur': self.p2.id})), {v1})   # ne peut pas lire celles de P2
