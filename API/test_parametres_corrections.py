"""Corrections de la page Paramètres (secteurs, types de prix, devises & taux).

- Secteur : code en double -> 400 avec un message clair (avant : 500 IntegrityError).
- Type de prix utilisé par des prix : suppression refusée en 400 (avant : 500 ProtectedError).
- Un seul type « par défaut » affiché par entreprise (le sien passe avant le type partagé).
- Taux de change : création sans date -> 201 (avant : 500 « Expected a `date`… »).
- Modifications réservées aux administrateurs ; objets partagés (company vide) et devises /
  taux (communs à toutes les entreprises) : super-administrateur seulement. Lecture inchangée.
"""
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from .models import (Categorie, Company, Currency, ExchangeRate, PrixProduit, Produit, Secteur,
                     TypePrix, UserProfile)
from .distribution_models import LivreurDistribution


class BaseParametres(TestCase):
    def setUp(self):
        self.co = Company.objects.create(name='Société A', code='A')
        self.autre = Company.objects.create(name='Société B', code='B')
        TypePrix.objects.filter(code='DETAIL', company__isnull=True).delete()
        self.detail = TypePrix.objects.create(code='DETAIL', libelle='Détail', is_default=True)

    def client_pour(self, username, staff=False, superuser=False, livreur=False, company=None):
        u = User.objects.create_user(username, password='x', is_staff=staff, is_superuser=superuser)
        UserProfile.objects.update_or_create(user=u, defaults={'company': company or self.co})
        if livreur:
            LivreurDistribution.objects.create(matricule=username.upper(), nom=username, telephone='0', user=u)
        api = APIClient()
        self.assertTrue(api.login(username=username, password='x'))
        return api


class SecteursTests(BaseParametres):
    def test_code_en_double_400_message_clair(self):
        api = self.client_pour('gerant', staff=True)
        r = api.post('/API/secteurs/', {'code': 'NORD', 'nom': 'Nord'}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        r = api.post('/API/secteurs/', {'code': 'nord', 'nom': 'Nord bis'}, format='json')
        self.assertEqual(r.status_code, 400, r.content)
        msg = ' '.join(r.json()['code'])
        self.assertIn('existe déjà', msg)
        self.assertIn('Pour corriger', msg)
        self.assertEqual(Secteur.objects.filter(code='NORD').count(), 1)

    def test_modification_secteur_par_admin(self):
        api = self.client_pour('gerant', staff=True)
        sid = api.post('/API/secteurs/', {'code': 'SUD', 'nom': 'Sud'}, format='json').json()['id']
        r = api.patch(f'/API/secteurs/{sid}/', {'nom': 'Sud corrigé', 'couleur': '#112233', 'code': 'SUD'}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        s = Secteur.objects.get(pk=sid)
        self.assertEqual((s.nom, s.couleur, s.company_id), ('Sud corrigé', '#112233', self.co.id))

    def test_non_admin_lit_mais_ne_cree_pas(self):
        Secteur.objects.create(code='EST', nom='Est', company=self.co)
        api = self.client_pour('employe')
        self.assertEqual(api.get('/API/secteurs/').status_code, 200)
        r = api.post('/API/secteurs/', {'code': 'PIRATE', 'nom': 'Pirate'}, format='json')
        self.assertEqual(r.status_code, 403)
        self.assertIn('Seul un administrateur', r.json()['detail'])
        self.assertFalse(Secteur.objects.filter(code='PIRATE').exists())

    def test_livreur_staff_ne_cree_pas(self):
        api = self.client_pour('liv', staff=True, livreur=True)
        self.assertEqual(api.post('/API/secteurs/', {'code': 'X1', 'nom': 'X'}, format='json').status_code, 403)

    def test_secteur_partage_super_admin_seulement(self):
        partage = Secteur.objects.create(code='COMMUN', nom='Commun', company=None)
        admin = self.client_pour('gerant', staff=True)
        self.assertEqual(admin.patch(f'/API/secteurs/{partage.id}/', {'is_active': False}, format='json').status_code, 403)
        self.assertTrue(Secteur.objects.get(pk=partage.id).is_active)
        sup = self.client_pour('root', staff=True, superuser=True)
        self.assertEqual(sup.patch(f'/API/secteurs/{partage.id}/', {'is_active': False}, format='json').status_code, 200)


class TypesPrixTests(BaseParametres):
    def test_non_admin_403(self):
        api = self.client_pour('employe')
        self.assertEqual(api.get('/API/types-prix/').status_code, 200)
        r = api.post('/API/types-prix/', {'code': 'PIRATE', 'libelle': 'Pirate'}, format='json')
        self.assertEqual(r.status_code, 403)
        self.assertIn('Seul un administrateur', r.json()['detail'])
        self.assertEqual(api.patch(f'/API/types-prix/{self.detail.id}/', {'is_active': False}, format='json').status_code, 403)
        self.assertTrue(TypePrix.objects.get(pk=self.detail.id).is_active)

    def test_admin_entreprise_ne_modifie_pas_detail_partage_mais_son_type(self):
        api = self.client_pour('gerant', staff=True)
        self.assertEqual(api.patch(f'/API/types-prix/{self.detail.id}/', {'is_active': False}, format='json').status_code, 403)
        self.assertEqual(api.put(f'/API/types-prix/{self.detail.id}/', {'code': 'DETAIL', 'libelle': 'Piraté'}, format='json').status_code, 403)
        self.assertEqual(api.delete(f'/API/types-prix/{self.detail.id}/').status_code, 403)
        d = TypePrix.objects.get(pk=self.detail.id)
        self.assertTrue(d.is_active)
        self.assertEqual(d.libelle, 'Détail')
        r = api.post('/API/types-prix/', {'code': 'GROS', 'libelle': 'Gros'}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        tid = r.json()['id']
        self.assertEqual(TypePrix.objects.get(pk=tid).company_id, self.co.id)
        r = api.patch(f'/API/types-prix/{tid}/', {'libelle': 'Gros modifié'}, format='json')
        self.assertEqual(r.status_code, 200, r.content)

    def test_admin_ne_modifie_pas_le_type_d_une_autre_entreprise(self):
        t = TypePrix.objects.create(code='AUTRE', libelle='Autre', company=self.autre)
        api = self.client_pour('gerant', staff=True)
        self.assertIn(api.patch(f'/API/types-prix/{t.id}/', {'libelle': 'x'}, format='json').status_code, (403, 404))

    def test_super_admin_modifie_detail(self):
        api = self.client_pour('root', staff=True, superuser=True)
        r = api.patch(f'/API/types-prix/{self.detail.id}/', {'libelle': 'Détail (prix public)'}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(TypePrix.objects.get(pk=self.detail.id).libelle, 'Détail (prix public)')

    def test_un_seul_defaut_affiche_et_modifier_conserve_defaut(self):
        api = self.client_pour('gerant', staff=True)
        tid = api.post('/API/types-prix/', {'code': 'GROS', 'libelle': 'Gros'}, format='json').json()['id']
        self.assertEqual(api.patch(f'/API/types-prix/{tid}/', {'is_default': True}, format='json').status_code, 200)
        data = api.get('/API/types-prix/?page_size=1000').json()
        liste = data['results'] if isinstance(data, dict) else data
        defauts = [t['code'] for t in liste if t['is_default']]
        self.assertEqual(defauts, ['GROS'])
        self.assertEqual(TypePrix.get_default(self.co).id, tid)
        # le type partagé reste le défaut des autres entreprises
        self.assertEqual(TypePrix.get_default(self.autre).id, self.detail.id)
        # modification du libellé (formulaire : is_default non envoyé) -> reste par défaut
        r = api.put(f'/API/types-prix/{tid}/', {'code': 'GROS', 'libelle': 'Gros 2', 'description': '', 'ordre': 1}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue(TypePrix.objects.get(pk=tid).is_default)
        # étoile sur DETAIL (partagé) : le défaut propre est retiré, DETAIL inchangé en base
        r = api.patch(f'/API/types-prix/{self.detail.id}/', {'is_default': True}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertFalse(TypePrix.objects.get(pk=tid).is_default)
        self.assertEqual(TypePrix.get_default(self.co).id, self.detail.id)

    def test_suppression_type_utilise_400(self):
        api = self.client_pour('gerant', staff=True)
        tid = api.post('/API/types-prix/', {'code': 'GROS', 'libelle': 'Gros'}, format='json').json()['id']
        cat = Categorie.objects.create(nom='Boissons', company=self.co)
        p = Produit.objects.create(reference='P1', designation='Eau', prixU=Decimal('10'), company=self.co, categorie=cat)
        PrixProduit.objects.create(produit=p, type_prix_id=tid, prix=Decimal('9'))
        r = api.delete(f'/API/types-prix/{tid}/')
        self.assertEqual(r.status_code, 400, r.content)
        self.assertIn('utilisé par 1 prix', r.json()['error'])
        self.assertIn('Pour corriger', r.json()['error'])
        self.assertTrue(TypePrix.objects.filter(pk=tid).exists())
        PrixProduit.objects.filter(type_prix_id=tid).delete()
        self.assertEqual(api.delete(f'/API/types-prix/{tid}/').status_code, 204)


class DevisesTauxTests(BaseParametres):
    def setUp(self):
        super().setUp()
        self.dzd = Currency.objects.get_or_create(code='DZD', defaults={'name': 'Dinar', 'symbol': 'DA'})[0]
        self.eur = Currency.objects.get_or_create(code='EUR', defaults={'name': 'Euro', 'symbol': '€'})[0]

    def test_taux_sans_date_201(self):
        api = self.client_pour('root', staff=True, superuser=True)
        r = api.post('/API/exchange-rates/', {'from_currency': self.eur.id, 'to_currency': self.dzd.id, 'rate': 150}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(len(r.json()['date']), 10)
        self.assertEqual(ExchangeRate.objects.get(from_currency=self.eur, to_currency=self.dzd).rate, Decimal('150'))
        # même jour : mise à jour
        r = api.post('/API/exchange-rates/', {'from_currency': self.eur.id, 'to_currency': self.dzd.id, 'rate': 151}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(ExchangeRate.objects.filter(from_currency=self.eur).count(), 1)

    def test_taux_invalide_400(self):
        api = self.client_pour('root', staff=True, superuser=True)
        self.assertEqual(api.post('/API/exchange-rates/', {'from_currency': self.eur.id, 'to_currency': self.dzd.id, 'rate': -5}, format='json').status_code, 400)
        self.assertEqual(api.post('/API/exchange-rates/', {'from_currency': self.eur.id, 'to_currency': self.eur.id, 'rate': 2}, format='json').status_code, 400)

    def test_devises_taux_ecriture_super_admin_seulement(self):
        for nom, kw in (('employe', {}), ('gerant', {'staff': True}), ('liv', {'staff': True, 'livreur': True})):
            api = self.client_pour(nom, **kw)
            self.assertEqual(api.get('/API/currencies/').status_code, 200)
            self.assertEqual(api.get('/API/exchange-rates/').status_code, 200)
            self.assertEqual(api.post('/API/currencies/', {'code': 'GBP', 'name': 'Livre', 'symbol': '£'}, format='json').status_code, 403, nom)
            self.assertEqual(api.post('/API/exchange-rates/', {'from_currency': self.eur.id, 'to_currency': self.dzd.id, 'rate': 1}, format='json').status_code, 403, nom)
        self.assertFalse(Currency.objects.filter(code='GBP').exists())
        sup = self.client_pour('root', staff=True, superuser=True)
        self.assertEqual(sup.post('/API/currencies/', {'code': 'GBP', 'name': 'Livre', 'symbol': '£'}, format='json').status_code, 201)
