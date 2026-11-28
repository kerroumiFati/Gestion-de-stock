"""L'ancienne page /produits/ plantait (500 : lien vers « addProduit » qui n'existe plus) et
listait tout le catalogue sans connexion. Elle est supprimée : 404, jamais 500 ni la liste."""
from decimal import Decimal

from django.test import TestCase

from .models import Categorie, Produit


class PageProduitsSupprimeeTests(TestCase):
    def test_produits_404_sans_catalogue(self):
        Produit.objects.create(reference='SECRET', code_barre='1', designation='Produit secret',
                               prixU=Decimal('10'), categorie=Categorie.objects.create(nom='C'))
        r = self.client.get('/produits/')
        self.assertEqual(r.status_code, 404)
        self.assertNotIn('Produit secret', r.content.decode('utf-8', 'replace'))
