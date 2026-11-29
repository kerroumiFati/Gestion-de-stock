"""Corrections stock (test fonctionnel catalogue & stock) :
liste des stocks filtrée côté serveur, chargement de van atomique, annulation d'un brouillon de
transfert, stock d'un van à une date passée, stock théorique d'inventaire = stock du dépôt."""
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import Client, TestCase
from django.utils import timezone

from .models import (Categorie, InventoryLine, InventorySession, ProductStock, Produit, StockMove,
                     TransfertStock, LigneTransfertStock, Warehouse)
from .stock_utils import appliquer_mouvement


class BaseStock(TestCase):
    def setUp(self):
        self.user = User.objects.create_user('gerant_sc', password='x', is_staff=True, is_superuser=True)
        self.web = Client()
        self.web.force_login(self.user)
        cat = Categorie.objects.create(nom='Cat SC')
        self.depot = Warehouse.objects.create(name='Dépôt central', code='DEPOT')
        self.van = Warehouse.objects.create(name='Van 03', code='VAN-03')
        self.lait = Produit.objects.create(reference='LAIT-UHT-1', code_barre='11', designation='Lait UHT 1 L',
                                           categorie=cat, prixU=Decimal('100'))
        self.eau = Produit.objects.create(reference='EAU-15', code_barre='12', designation='Eau 1,5 L',
                                          categorie=cat, prixU=Decimal('40'))
        appliquer_mouvement(self.lait, self.depot, 288, 'AJUST')
        appliquer_mouvement(self.lait, self.van, 30, 'AJUST')
        appliquer_mouvement(self.eau, self.depot, 936, 'AJUST')
        appliquer_mouvement(self.eau, self.van, 170, 'AJUST')

    def stock(self, produit, w):
        ps = ProductStock.objects.filter(produit=produit, warehouse=w).first()
        return ps.quantity if ps else 0


class StocksListServeurTests(BaseStock):
    def setUp(self):
        super().setUp()
        # 60 produits supplémentaires dans le dépôt : la liste fait plus d'une page (50 lignes)
        cat = Categorie.objects.first()
        for i in range(60):
            p = Produit.objects.create(reference=f'ZZ-{i:03d}', code_barre=f'9{i:03d}', designation=f'Divers {i}',
                                       categorie=cat, prixU=Decimal('1'))
            ProductStock.objects.create(produit=p, warehouse=self.depot, quantity=5)

    def refs(self, r):
        return [s.produit.reference for s in r.context['stocks']]

    def test_recherche_couvre_toutes_les_pages(self):
        r = self.web.get('/page/stocks_list/', {'q': 'lait-uht'})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(sorted((s.warehouse.code for s in r.context['stocks'])), ['DEPOT', 'VAN-03'])
        self.assertEqual(r.context['compteurs']['all'], 2)

    def test_filtre_entrepot_par_id_et_par_code(self):
        for valeur in (str(self.van.id), 'VAN-03', 'van-03'):
            r = self.web.get('/page/stocks_list/', {'entrepot': valeur})
            self.assertEqual(r.status_code, 200, valeur)
            self.assertEqual(sorted(self.refs(r)), ['EAU-15', 'LAIT-UHT-1'], valeur)
            self.assertEqual(r.context['selected_entrepot'], str(self.van.id))

    def test_page_2_avec_filtre_et_valeurs_invalides_sans_erreur_500(self):
        r = self.web.get('/page/stocks_list/', {'page': 2, 'entrepot': 'VAN-03'})
        self.assertEqual(r.status_code, 200)
        r = self.web.get('/page/stocks_list/', {'page': 2, 'entrepot': str(self.depot.id)})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(r.context['stocks']), 62 - 50)
        for params in ({'entrepot': 'INCONNU'}, {'entrepot': '999999'}, {'page': 'abc'}, {'client': 'x'},
                       {'statut': 'bizarre'}, {'type': '<b>'}):
            r = self.web.get('/page/stocks_list/', params)
            self.assertEqual(r.status_code, 200, params)
        r = self.web.get('/page/stocks_list/', {'entrepot': 'INCONNU'})
        self.assertEqual(r.context['stocks'].paginator.count, 64)   # filtre ignoré

    def test_filtres_type_statut_et_vides(self):
        ProductStock.objects.filter(produit__reference='ZZ-000').update(quantity=0)
        r = self.web.get('/page/stocks_list/', {'type': 'van'})
        self.assertEqual(r.context['stocks'].paginator.count, 2)
        r = self.web.get('/page/stocks_list/', {'statut': 'rupture'})
        self.assertEqual(self.refs(r), ['ZZ-000'])
        r = self.web.get('/page/stocks_list/', {'hide_empty': 'on'})
        self.assertEqual(r.context['stocks'].paginator.count, 63)


class ChargerVanTests(BaseStock):
    def post(self, produits):
        return self.web.post('/page/charger_van/', {'van': self.van.id, 'entrepot_source': self.depot.id,
                                                    'produits': produits},
                             HTTP_X_REQUESTED_WITH='XMLHttpRequest')

    def test_chargement_refuse_ne_laisse_aucun_transfert(self):
        r = self.post('LAIT-UHT-1,788\nEAU-15,10')
        self.assertEqual(r.status_code, 400)
        msg = r.json()['message']
        self.assertIn('Stock insuffisant dans Dépôt central pour Lait UHT 1 L : disponible 288, demandé 788', msg)
        self.assertIn('Pour corriger', msg)
        self.assertNotIn('Transfert créé', msg)
        self.assertEqual(TransfertStock.objects.count(), 0)
        self.assertEqual(LigneTransfertStock.objects.count(), 0)
        self.assertEqual(self.stock(self.lait, self.depot), 288)
        self.assertEqual(self.stock(self.eau, self.depot), 936)

    def test_reference_inconnue_refusee_sans_transfert(self):
        r = self.post('INCONNU,5')
        self.assertEqual(r.status_code, 400)
        self.assertIn('introuvable', r.json()['message'])
        self.assertEqual(TransfertStock.objects.count(), 0)

    def test_chargement_valide(self):
        r = self.post('LAIT-UHT-1,12')
        self.assertEqual(r.status_code, 200, r.content)
        t = TransfertStock.objects.get()
        self.assertEqual(t.statut, 'valide')
        self.assertEqual(self.stock(self.lait, self.depot), 276)
        self.assertEqual(self.stock(self.lait, self.van), 42)


class AnnulerTransfertTests(BaseStock):
    def creer(self, statut='brouillon'):
        t = TransfertStock.objects.create(entrepot_source=self.depot, entrepot_destination=self.van,
                                          demandeur=self.user)
        LigneTransfertStock.objects.create(transfert=t, produit=self.lait, quantite=5)
        if statut == 'valide':
            t.valider(self.user)
        return t

    def test_annuler_un_brouillon(self):
        t = self.creer()
        r = self.web.post(f'/stock/transferts/{t.id}/annuler/')
        self.assertEqual(r.status_code, 200, r.content)
        t.refresh_from_db()
        self.assertEqual(t.statut, 'annule')
        self.assertEqual(self.stock(self.lait, self.depot), 288)
        # le bouton « Annuler » figure dans la liste pour un brouillon uniquement
        t2 = self.creer()
        page = self.web.get('/page/transferts_list/').content.decode()
        self.assertIn(f'data-id="{t2.id}"', page)
        self.assertNotIn(f'data-id="{t.id}"', page)

    def test_transfert_valide_non_annulable_ici(self):
        t = self.creer('valide')
        r = self.web.post(f'/stock/transferts/{t.id}/annuler/')
        self.assertEqual(r.status_code, 400)
        t.refresh_from_db()
        self.assertEqual(t.statut, 'valide')

    def test_get_refuse_et_filtres_invalides_sans_500(self):
        t = self.creer()
        self.assertEqual(self.web.get(f'/stock/transferts/{t.id}/annuler/').status_code, 405)
        for params in ({'source': 'DEPOT'}, {'destination': 'x'}, {'statut': 'nimporte'}):
            self.assertEqual(self.web.get('/page/transferts_list/', params).status_code, 200, params)


class StockVanALaDateTests(BaseStock):
    def test_stock_du_van_hier_ne_soustrait_que_ses_mouvements(self):
        hier = timezone.localdate() - timedelta(days=1)
        il_y_a_3j = timezone.now() - timedelta(days=3)
        StockMove.objects.update(date=il_y_a_3j)
        # aujourd'hui : +8 dans le van, -50 au dépôt (ne doit pas influencer le van)
        appliquer_mouvement(self.lait, self.van, 8, 'AJUST')
        appliquer_mouvement(self.lait, self.depot, -50, 'AJUST')
        r = self.web.get('/page/stock_dashboard/', {'van': 'VAN-03', 'date': hier.isoformat()})
        self.assertEqual(r.status_code, 200)
        stats = r.context['van_stats'][0]
        quantites = {s['produit'].reference: s['quantity'] for s in stats['stocks']}
        self.assertEqual(quantites['LAIT-UHT-1'], 30)    # 38 actuel - 8 du van (avant : 38 - 8 + 50)
        self.assertEqual(quantites['EAU-15'], 170)
        self.assertEqual(stats['total_quantite'], 200)


class InventaireStockDepotTests(BaseStock):
    def test_saisie_masse_et_export_utilisent_le_stock_du_depot(self):
        from .inventaire_utils import stock_theorique
        session = InventorySession.objects.create(numero='INV-SC-1', created_by=self.user, warehouse=self.depot)
        self.eau.refresh_from_db()
        self.assertEqual(self.eau.quantite, 1106)                     # total tous dépôts
        self.assertEqual(stock_theorique(session, self.eau), 936)     # dépôt inventorié
        api = Client()
        api.force_login(self.user)
        r = api.post(f'/API/inventaires/{session.id}/saisie_masse/',
                     data={'lignes': [{'reference': 'EAU-15', 'counted_qty': 936}]}, content_type='application/json')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(InventoryLine.objects.get(session=session, produit=self.eau).snapshot_qty, 936)
        # Validation avec la quantité théorique proposée : aucun écart, stock inchangé
        appliquer = api.post(f'/API/inventaires/{session.id}/validate/')
        self.assertIn(appliquer.status_code, (200, 400), appliquer.content)
        self.assertEqual(self.stock(self.eau, self.depot), 936)

    def test_sans_depot_retombe_sur_le_total(self):
        from .inventaire_utils import stock_theorique
        session = InventorySession.objects.create(numero='INV-SC-2', created_by=self.user)
        self.lait.refresh_from_db()
        self.assertEqual(stock_theorique(session, self.lait), 318)
