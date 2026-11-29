"""Codes prix (STANDARD, RAMADAN…) : lecture pour tous, écriture pour les administrateurs ;
un code partagé (sans entreprise) n'est modifiable que par le super-administrateur."""
from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from .models import CodePrix, Company, UserProfile

URL = '/API/codes-prix/'


class CodesPrixAdminTests(TestCase):
    def setUp(self):
        self.co = Company.objects.create(name='A', code='A')
        self.partage = CodePrix.objects.create(code='STANDARD', libelle='Standard')

    def api(self, username, staff=False, superuser=False):
        u = User.objects.create_user(username, password='x', is_staff=staff, is_superuser=superuser)
        UserProfile.objects.update_or_create(user=u, defaults={'company': self.co})
        a = APIClient(); a.force_authenticate(u); return a

    def test_simple_utilisateur_lit_mais_n_ecrit_pas(self):
        a = self.api('employe')
        self.assertEqual(a.get(URL).status_code, 200)
        self.assertEqual(a.post(URL, {'code': 'X', 'libelle': 'X'}, format='json').status_code, 403)

    def test_admin_entreprise_cree_le_sien_mais_pas_le_partage(self):
        a = self.api('gerant', staff=True)
        r = a.post(URL, {'code': 'RAMA', 'libelle': 'Ramadan'}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(CodePrix.objects.get(code='RAMA').company, self.co)
        self.assertEqual(a.patch(f'{URL}{self.partage.id}/', {'libelle': 'Pirate'}, format='json').status_code, 403)

    def test_super_admin_modifie_le_partage(self):
        a = self.api('root', staff=True, superuser=True)
        self.assertEqual(a.patch(f'{URL}{self.partage.id}/', {'libelle': 'Std'}, format='json').status_code, 200)
