"""Erreurs techniques de l'API (API/erreurs.py) : l'utilisateur reçoit un message simple avec une
référence, SANS détail interne ; le détail complet est dans les journaux sous la même référence."""
import re
from unittest import mock

from django.contrib.auth.models import User
from django.test import RequestFactory, TestCase
from rest_framework.response import Response
from rest_framework.test import APIClient

from .distribution_models import LivreurDistribution
from .erreurs import ErreursApiMiddleware

REF = re.compile(r'ERR-\d{8}-[0-9A-F]{6}')


class ErreursApiTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser('admin', 'a@a.fr', 'x')
        self.api = APIClient()
        self.api.force_authenticate(self.admin)

    def test_erreur_imprevue_message_simple_pour_l_utilisateur_detail_au_journal(self):
        boom = KeyError('api_livreur_distribution_matricule_key')
        with mock.patch('API.distribution_views.LivreurViewSet._creer_livreur', side_effect=boom), \
                self.assertLogs('API.erreurs', level='ERROR') as journal:
            r = self.api.post('/API/livreurs/', {'matricule': 'X1', 'nom': 'Test', 'telephone': '0',
                                                 'password': 'secret123'}, format='json')
        self.assertEqual(r.status_code, 500)
        corps = r.json()
        self.assertRegex(corps['reference'], REF)
        self.assertEqual(corps['error'], "Problème technique sur le serveur. Vérifiez avec le support "
                                         f"en donnant la référence {corps['reference']}.")
        # Aucun détail interne pour l'utilisateur
        self.assertNotIn('KeyError', r.content.decode())
        self.assertNotIn('api_livreur_distribution', r.content.decode())
        self.assertEqual(set(corps), {'error', 'reference'})
        # Journal : même référence, requête, utilisateur, erreur réelle, traceback ; mot de passe masqué
        ligne = '\n'.join(journal.output)
        self.assertIn(corps['reference'], ligne)
        self.assertIn('POST /API/livreurs/', ligne)
        self.assertIn('admin (id', ligne)
        self.assertIn('"matricule": "X1"', ligne)
        self.assertIn('"password": "***"', ligne)
        self.assertNotIn('secret123', ligne)
        self.assertIn("KeyError : 'api_livreur_distribution_matricule_key'", ligne)
        self.assertIn('Traceback', ligne)
        self.assertIn('_creer_livreur', ligne)

    def test_reponse_500_construite_par_une_vue_detail_cache_et_journalise(self):
        """Ex. affecter_livreur : {'error': 'Erreur inattendue: <détail>'} en 500."""
        requete = RequestFactory().post('/API/distribution/commandes/1/affecter_livreur/')
        requete.user = self.admin
        vue = lambda req: Response({'success': False, 'error': 'Erreur inattendue: relation "x" does not exist'}, status=500)

        def rendu(req):
            from rest_framework.renderers import JSONRenderer
            r = vue(req); r.accepted_renderer = JSONRenderer(); r.accepted_media_type = 'application/json'
            r.renderer_context = {}; r.render(); return r
        with self.assertLogs('API.erreurs', level='ERROR') as journal:
            r = ErreursApiMiddleware(rendu)(requete)
        self.assertEqual(r.status_code, 500)
        self.assertNotIn('does not exist', r.content.decode())
        self.assertIn('Vérifiez avec le support', r.content.decode())
        ref = re.search(REF, r.content.decode()).group(0)
        self.assertIn(ref, '\n'.join(journal.output))
        self.assertIn('Erreur inattendue: relation \\"x\\" does not exist', '\n'.join(journal.output))

    def test_erreurs_prevues_inchangees(self):
        LivreurDistribution.objects.create(matricule='DEJA', nom='Déjà', telephone='0')
        r = self.api.post('/API/livreurs/', {'matricule': 'DEJA', 'nom': 'Autre', 'telephone': '0'}, format='json')
        self.assertEqual(r.status_code, 400)
        self.assertIn('Ce matricule existe déjà', r.content.decode())
        self.assertNotIn('reference', r.json())
        self.assertEqual(APIClient().get('/API/livreurs/').status_code, 401)
        self.assertEqual(self.api.get('/API/livreurs/999999/').status_code, 404)

    def test_vue_django_hors_drf_sous_api(self):
        requete = RequestFactory().get('/API/export/stock/?x=1')
        requete.user = self.admin
        with self.assertLogs('API.erreurs', level='ERROR') as journal:
            r = ErreursApiMiddleware(lambda req: None).process_exception(requete, ZeroDivisionError('division by zero'))
        self.assertEqual(r.status_code, 500)
        self.assertNotIn('ZeroDivisionError', r.content.decode())
        self.assertIn('Vérifiez avec le support', r.content.decode())
        self.assertIn('GET /API/export/stock/?x=1', '\n'.join(journal.output))
        self.assertIn('ZeroDivisionError : division by zero', '\n'.join(journal.output))

    def test_pages_web_non_concernees(self):
        requete = RequestFactory().get('/admindash/')
        requete.user = self.admin
        self.assertIsNone(ErreursApiMiddleware(lambda req: None).process_exception(requete, ValueError('x')))
