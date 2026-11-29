from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth import authenticate, login, logout
from django.http import HttpResponse, HttpResponseRedirect
from django.views.generic import TemplateView
from django.conf import settings
from django.contrib import messages
from .forms import *
from .forms_users import UserAdminForm, GroupAdminForm
from API.models import Produit, UserProfile
from django.contrib.auth.models import User, Group
from django.contrib.auth.decorators import user_passes_test
from API.audit import log_event
import json

def login_view(request):
    return render(request, "login.html",)


from django.contrib.auth.decorators import login_required

@login_required
def dashboard(request):
    # Render the original master page layout
    return render(request, 'frontoffice/master_page.html')


@login_required
def page(request, name: str):
    # Serve partial pages used by the sidebar navigation
    # Protect the admin page for staff only
    if name in ('admin', 'produits_supprimes', 'audit') and not (request.user.is_authenticated and request.user.is_staff):
        return HttpResponse('Accès refusé', status=403)

    # Tableau des bénéfices : administrateur de l'entreprise uniquement (le PIN est
    # demandé ensuite par la page et contrôlé par l'API)
    if name == 'rapport_benefices':
        from API.benefices_acces import est_admin
        if not est_admin(request.user):
            return render(request, 'frontoffice/page/acces_refuse.html', {
                'titre': 'Accès réservé',
                'message': "Le tableau de bord des bénéfices est réservé à l'administrateur de l'entreprise.",
            })   # statut 200 : la navigation du site affiche ce message ; les données restent bloquées par l'API

    # Handle stock management pages with data
    if name == 'entrepots_list':
        return entrepots_list(request)
    elif name == 'stocks_list':
        return stocks_list(request)
    elif name == 'transferts_list':
        return transferts_list(request)
    elif name == 'charger_van':
        return charger_van(request)
    elif name == 'stock_dashboard':
        return stock_dashboard(request)
    elif name == 'stock_management':
        return render(request, 'frontoffice/page/stock_management.html')
    elif name == 'livreur_mobile':
        # Vérifier que l'utilisateur est dans le groupe "livreurs" ou est admin
        if not (request.user.is_staff or request.user.groups.filter(name='livreurs').exists()):
            return HttpResponse('Accès refusé. Seuls les livreurs et administrateurs peuvent accéder à cette application.', status=403)
        return render(request, 'frontoffice/page/livreur_mobile.html')
    elif name == 'config_clients_chauffeurs':
        return render(request, 'frontoffice/page/config_clients_chauffeurs.html')
    elif name == 'livreurs':
        return render(request, 'frontoffice/page/livreurs.html')
    elif name == 'tournees':
        return render(request, 'frontoffice/page/tournees.html')
    elif name == 'distribution_dashboard':
        return render(request, 'frontoffice/page/distribution_dashboard.html')
    elif name == 'clients_solde_dashboard':
        return render(request, 'frontoffice/page/clients_solde_dashboard.html')
    elif name == 'commandes_clients_mobile':
        return commandes_clients_mobile(request)
    elif name == 'distribution_test':
        return render(request, 'frontoffice/page/distribution_test.html')
    elif name == 'nav_test':
        return render(request, 'frontoffice/page/nav_test.html')
    elif name == 'stats_livreurs':
        return render(request, 'frontoffice/page/stats_livreurs.html')
    elif name == 'objectifs_vendeurs':
        return render(request, 'frontoffice/page/objectifs_vendeurs.html')
    elif name == 'etat_livreurs':
        return render(request, 'frontoffice/page/etat_livreurs.html')
    elif name == 'visites_clients':
        return render(request, 'frontoffice/page/visites_clients.html')
    elif name == 'historique_tournees':
        return render(request, 'frontoffice/page/historique_tournees.html')

    # Protect currency management under paramètres: page accessible but section is guarded in template
    template_path = f'frontoffice/page/{name}.html'
    try:
        return render(request, template_path)
    except Exception:
        # Basic 404 content for missing pages
        return HttpResponse(f'Page {name} introuvable', status=404)


class LoginView(TemplateView):

  template_name = 'login.html'

  def post(self, request, **kwargs):

    username = request.POST.get('username', False)
    password = request.POST.get('password', False)
    user = authenticate(username=username, password=password)
    if user is not None and user.is_active:
        login(request, user)
        return HttpResponseRedirect(settings.LOGIN_REDIRECT_URL )
    messages.success(request, 'mot de passe ou nom d''utilisateur incorrect')
    return render(request, self.template_name)


class LogoutView(TemplateView):

  template_name = 'login.html'

  def get(self, request, **kwargs):
    logout(request)
    messages.success(request, 'Vous avez été déconnecté avec succès.')
    return render(request, self.template_name)


def staff_required(view):
    return user_passes_test(lambda u: u.is_authenticated and u.is_staff)(view)

def _users_visibles(request):
    """Utilisateurs que l'administrateur connecté peut voir / modifier.

    - superutilisateur : tous ;
    - administrateur rattaché à une entreprise : les utilisateurs de son entreprise
      (et lui-même) ;
    - administrateur sans entreprise (installation mono-société historique) : tous,
      pour ne pas bloquer les administrateurs existants.
    """
    qs = User.objects.all()
    me = request.user
    if me.is_superuser:
        return qs
    profile = UserProfile.objects.filter(user=me).select_related('company').first()
    company = profile.company if profile else None
    if company is None:
        return qs
    from django.db.models import Q
    return qs.filter(Q(profile__company=company) | Q(pk=me.pk)).distinct()


@staff_required
def users_list(request):
    users = _users_visibles(request).order_by('username')
    return render(request, 'frontoffice/users_list.html', {'users': users})

@staff_required
def user_create(request):
    if request.method == 'POST':
        form = UserAdminForm(request.POST)
        if form.is_valid():
            user = form.save(commit=False)
            pwd = form.cleaned_data.get('password')
            if pwd:
                user.set_password(pwd)
            else:
                user.set_unusable_password()
            user.save()
            form.save_m2m()

            # Créer le UserProfile avec la company de l'utilisateur connecté
            if hasattr(request.user, 'profile') and request.user.profile.company:
                UserProfile.objects.create(
                    user=user,
                    company=request.user.profile.company,
                    role='employee'
                )

            messages.success(request, 'Utilisateur créé avec succès')
            log_event(request, 'user.create', target=user, metadata={'username': user.username})
            return redirect('users_list')
    else:
        form = UserAdminForm()
    return render(request, 'frontoffice/user_form.html', {'form': form, 'title': 'Nouvel utilisateur'})

@staff_required
def user_edit(request, user_id):
    user = get_object_or_404(_users_visibles(request), pk=user_id)
    if request.method == 'POST':
        form = UserAdminForm(request.POST, instance=user)
        if form.is_valid():
            user = form.save(commit=False)
            pwd = form.cleaned_data.get('password')
            if pwd:
                user.set_password(pwd)
            user.save()
            form.save_m2m()

            # Créer le UserProfile si l'utilisateur n'en a pas
            if not hasattr(user, 'profile'):
                if hasattr(request.user, 'profile') and request.user.profile.company:
                    UserProfile.objects.create(
                        user=user,
                        company=request.user.profile.company,
                        role='employee'
                    )

            messages.success(request, 'Utilisateur mis à jour')
            log_event(request, 'user.update', target=user, metadata={'username': user.username})
            return redirect('users_list')
    else:
        form = UserAdminForm(instance=user)
    return render(request, 'frontoffice/user_form.html', {'form': form, 'title': 'Modifier utilisateur'})

@staff_required
def user_delete(request, user_id):
    user = get_object_or_404(_users_visibles(request), pk=user_id)
    if request.method == 'POST':
        username = user.username
        user.delete()
        messages.success(request, 'Utilisateur supprimé')
        log_event(request, 'user.delete', target=None, metadata={'username': username})
        return redirect('users_list')
    return render(request, 'frontoffice/user_delete_confirm.html', {'user': user})

@staff_required
def user_reset_password_confirm(request, user_id):
    user = get_object_or_404(_users_visibles(request), pk=user_id)
    if request.method == 'POST':
        import secrets, string
        provided_pwd = (request.POST.get('password') or '').strip()
        if provided_pwd:
            pwd = provided_pwd
        else:
            alphabet = string.ascii_letters + string.digits + '!@#$%^&*()-_=+'
            pwd = ''.join(secrets.choice(alphabet) for _ in range(12))
        # Optionally add minimal validation
        if len(pwd) < 8:
            messages.error(request, 'Le mot de passe doit contenir au moins 8 caractères.')
            return render(request, 'frontoffice/user_reset_confirm.html', {'user': user, 'prefilled': provided_pwd})
        user.set_password(pwd)
        user.save()
        log_event(request, 'user.password_reset', target=user, metadata={'username': user.username, 'mode': 'provided' if provided_pwd else 'generated'})
        return render(request, 'frontoffice/user_reset_result.html', {'user': user, 'new_password': pwd})
    return render(request, 'frontoffice/user_reset_confirm.html', {'user': user})

@staff_required
def roles_list(request):
    roles = Group.objects.all().order_by('name')
    return render(request, 'frontoffice/roles_list.html', {'roles': roles})

@staff_required
def role_create(request):
    """Créer un nouveau groupe/rôle"""
    if request.method == 'POST':
        form = GroupAdminForm(request.POST)
        if form.is_valid():
            group = form.save()
            messages.success(request, f'Groupe "{group.name}" créé avec succès')
            log_event(request, 'group.create', target=None, metadata={'group_name': group.name})
            return redirect('roles_list')
    else:
        form = GroupAdminForm()
    return render(request, 'frontoffice/group_form.html', {'form': form, 'title': 'Nouveau Groupe'})

@staff_required
def role_edit(request, role_id):
    """Modifier un groupe/rôle"""
    group = Group.objects.get(pk=role_id)
    if request.method == 'POST':
        form = GroupAdminForm(request.POST, instance=group)
        if form.is_valid():
            group = form.save()
            messages.success(request, f'Groupe "{group.name}" modifié avec succès')
            log_event(request, 'group.update', target=None, metadata={'group_name': group.name})
            return redirect('roles_list')
    else:
        form = GroupAdminForm(instance=group)
    return render(request, 'frontoffice/group_form.html', {'form': form, 'title': 'Modifier Groupe'})

@staff_required
def role_delete(request, role_id):
    """Supprimer un groupe/rôle"""
    group = Group.objects.get(pk=role_id)
    group_name = group.name
    group.delete()
    messages.success(request, f'Groupe "{group_name}" supprimé avec succès')
    log_event(request, 'group.delete', target=None, metadata={'group_name': group_name})
    return redirect('roles_list')

@staff_required
def role_edit_permissions(request, role_id):
    """Interface pour modifier les permissions d'un rôle"""
    from django.contrib.auth.models import Group, Permission
    role = Group.objects.get(pk=role_id)
    all_permissions = Permission.objects.all().order_by('content_type__model', 'codename')

    if request.method == 'POST':
        # Récupérer les permissions cochées
        selected_perms = request.POST.getlist('permissions')
        role.permissions.set(selected_perms)
        from API.views import log_event
        log_event(request, 'role.update_permissions', target=None, metadata={'role': role.name, 'permissions_count': len(selected_perms)})
        return redirect('/roles-admin/')

    return render(request, 'frontoffice/role_permissions.html', {
        'role': role,
        'all_permissions': all_permissions
    })

@staff_required
def admin_users(request):
    """Nouvelle interface moderne pour la gestion des utilisateurs, rôles et permissions"""
    return render(request, 'frontoffice/admin_users.html')

# def post_new(request):
 #   if request.method == "POST":
  #      form = ProduitForm(request.POST)
   #     if form.is_valid():
    #        produit = form.save()
     #       produit.save()
      #      return redirect('produits')
    #else :
     #   form = ProduitForm()
    #return render(request, 'frontoffice/produit_form.html', {'form': form})


@login_required
def caisse(request):
    """Vue pour la page de caisse (point de vente)"""
    return render(request, 'frontoffice/caisse_page.html')


# --- Distribution module simple page views ---
@login_required
def livreurs_page(request):
    # Render the master page - JavaScript will load the livreurs content based on URL
    return render(request, 'frontoffice/master_page.html')


@login_required
def commandes_clients_mobile_page(request):
    # Adresse directe (nouvel onglet, favori, actualisation) : le tableau de bord complet,
    # sinon la page arrive sans jQuery et les boutons (Affecter a un livreur...) ne font rien.
    return render(request, 'frontoffice/master_page.html')

@login_required
def tournees_page(request):
    # Render the master page - JavaScript will load the tournees content based on URL
    return render(request, 'frontoffice/master_page.html')

@login_required
def distribution_page(request):
    # Render the master page - JavaScript will load the distribution dashboard content based on URL
    return render(request, 'frontoffice/master_page.html')

@login_required
def clients_solde_dashboard_page(request):
    # Render the master page - JavaScript will load the clients solde dashboard content based on URL
    return render(request, 'frontoffice/master_page.html')

@login_required
def livreur_app_page(request):
    # Même règle que le fragment page('livreur_mobile') : livreurs et administrateurs.
    # L'utilisateur est déjà connecté : on refuse proprement au lieu de le renvoyer au login.
    if not (request.user.is_staff or request.user.groups.filter(name='livreurs').exists()):
        return HttpResponse('Accès refusé. Seuls les livreurs et administrateurs peuvent accéder à cette application.', status=403)

    # Render the master page - JavaScript will load the livreur mobile app content based on URL
    return render(request, 'frontoffice/master_page.html')

@login_required
def config_clients_chauffeurs_page(request):
    # Render the master page - JavaScript will load the config clients chauffeurs content based on URL
    return render(request, 'frontoffice/master_page.html')


def counts_all(request):
    produits = Produit.objects.all().count()
    return render(request, 'frontoffice/master_page.html', {'produits': produits})

@login_required
def change_password(request):
    if request.method != 'POST':
        return HttpResponse(status=405)
    current = (request.POST.get('current_password') or '').strip()
    newpwd = (request.POST.get('new_password') or '').strip()
    if not request.user.check_password(current):
        return HttpResponse(json.dumps({'error': 'Mot de passe actuel incorrect'}), status=400, content_type='application/json')
    if len(newpwd) < 8:
        return HttpResponse(json.dumps({'error': 'Le nouveau mot de passe doit contenir au moins 8 caractères'}), status=400, content_type='application/json')
    request.user.set_password(newpwd)
    request.user.save()
    # Rester connecté après changement
    user = authenticate(username=request.user.username, password=newpwd)
    if user is not None:
        login(request, user)
    return HttpResponse(json.dumps({'status': 'ok'}), content_type='application/json')


# ===========================
# Gestion de Stock - Vues personnalisées
# ===========================

from API.models import Warehouse, ProductStock, TransfertStock, LigneTransfertStock, StockMove, Produit, Currency, CodePrix, TypePrix, PrixProduit, Client
from API.distribution_models import LivreurDistribution
from django.db.models import Sum, Count, Q
from django.core.paginator import Paginator

def get_default_currency():
    """Récupérer la devise par défaut du système"""
    currency = Currency.objects.filter(is_default=True, is_active=True).first()
    if not currency:
        # Fallback sur la première devise active
        currency = Currency.objects.filter(is_active=True).first()
    return currency

@login_required
def entrepots_list(request):
    """Liste des entrepôts et vans"""
    entrepots = Warehouse.objects.all().order_by('code')

    # Ajouter les statistiques pour chaque entrepôt
    for entrepot in entrepots:
        # Ne compter que les produits avec stock > 0
        # Les produits supprimés (désactivés) ne comptent plus dans le stock
        stocks_actifs = entrepot.stocks.filter(produit__is_active=True)
        entrepot.nb_produits = stocks_actifs.filter(quantity__gt=0).count()
        entrepot.total_quantite = stocks_actifs.aggregate(Sum('quantity'))['quantity__sum'] or 0
        entrepot.valeur_stock = sum(
            stock.quantity * stock.produit.prixU
            for stock in stocks_actifs.select_related('produit')
            if stock.produit.prixU
        )
        # Vérifier si c'est un van
        entrepot.est_van = entrepot.code.upper().startswith('VAN')
        if entrepot.est_van:
            entrepot.livreur = LivreurDistribution.objects.filter(entrepot=entrepot).first()

    context = {
        'entrepots': entrepots,
        'title': 'Entrepôts & Vans',
        'currency': get_default_currency()
    }
    return render(request, 'frontoffice/page/entrepots_list.html', context)


@login_required
def _filtre_entreprise(request, queryset, champ='company'):
    """Mêmes règles que l'API (TenantFilterMixin) : administrateur (superuser/staff) = tout ;
    utilisateur d'une entreprise = son entreprise + les données sans entreprise ;
    utilisateur sans entreprise = seulement les données sans entreprise."""
    from API.tenant import filtrer
    return filtrer(queryset, request, champ)


STOCKS_LIST_STATUTS = ('ok', 'alert', 'critical', 'rupture')


def _q_statut_stock(statut):
    """Même règle que les badges du tableau : rupture (<= 0), critique (<= seuil critique),
    alerte (<= seuil d'alerte), sinon OK."""
    from django.db.models import F, Q
    rupture = Q(quantity__lte=0)
    critique = Q(quantity__lte=F('produit__seuil_critique'))
    alerte = Q(quantity__lte=F('produit__seuil_alerte'))
    if statut == 'rupture':
        return rupture
    if statut == 'critical':
        return ~rupture & critique
    if statut == 'alert':
        return ~rupture & ~critique & alerte
    return ~rupture & ~critique & ~alerte


def stocks_list(request):
    """Liste des stocks par entrepôt.
    Recherche et filtres appliqués CÔTÉ SERVEUR (avant : seulement sur la page affichée de 50 lignes) :
    q (référence, désignation, code-barres, code entrepôt), entrepot (id ; un code est aussi accepté),
    type (van / entrepot), statut (ok / alert / critical / rupture), hide_empty, client (prix), page.
    Une valeur inconnue ou invalide est ignorée (jamais d'erreur 500)."""
    from django.db.models import Count, Q
    client_id = (request.GET.get('client') or '').strip()
    recherche = (request.GET.get('q') or '').strip()
    type_entrepot = (request.GET.get('type') or '').strip().lower()
    statut = (request.GET.get('statut') or '').strip().lower()

    # Seulement les entrepôts / clients de l'entreprise de l'utilisateur
    entrepots = _filtre_entreprise(request, Warehouse.objects.all()).order_by('code')
    clients = _filtre_entreprise(request, Client.objects.all()).order_by('nom', 'prenom')

    # Entrepôt : id attendu ; un code (ancien lien, ex. « VAN-03 ») est aussi accepté
    entrepot_brut = (request.GET.get('entrepot') or '').strip()
    entrepot_sel = None
    if entrepot_brut:
        if entrepot_brut.isdigit():
            entrepot_sel = entrepots.filter(pk=int(entrepot_brut)).first()
        else:
            entrepot_sel = entrepots.filter(code__iexact=entrepot_brut).first()
    entrepot_id = str(entrepot_sel.pk) if entrepot_sel else ''

    # Produits supprimés (désactivés) exclus de la liste des stocks
    stocks = ProductStock.objects.select_related('produit', 'warehouse').prefetch_related('produit__conditionnements').filter(produit__is_active=True)
    stocks = _filtre_entreprise(request, stocks, 'warehouse__company')

    if entrepot_sel:
        stocks = stocks.filter(warehouse=entrepot_sel)
    if recherche:
        stocks = stocks.filter(Q(produit__reference__icontains=recherche) | Q(produit__designation__icontains=recherche)
                               | Q(produit__code_barre__icontains=recherche) | Q(warehouse__code__icontains=recherche)
                               | Q(warehouse__name__icontains=recherche))
    if type_entrepot == 'van':
        stocks = stocks.filter(warehouse__code__icontains='VAN')
    elif type_entrepot == 'entrepot':
        stocks = stocks.exclude(warehouse__code__icontains='VAN')
    else:
        type_entrepot = ''

    # Filtrer les stocks vides si demandé
    hide_empty = request.GET.get('hide_empty')
    if hide_empty:
        stocks = stocks.filter(quantity__gt=0)

    # Compteurs par statut (sur TOUTES les lignes filtrées, pas seulement la page)
    compteurs = stocks.aggregate(all=Count('id'), **{s: Count('id', filter=_q_statut_stock(s)) for s in STOCKS_LIST_STATUTS})
    if statut in STOCKS_LIST_STATUTS:
        stocks = stocks.filter(_q_statut_stock(statut))
    else:
        statut = ''

    stocks = stocks.order_by('warehouse__code', 'produit__reference')

    # Pagination
    paginator = Paginator(stocks, 50)
    page = request.GET.get('page', 1)
    stocks_page = paginator.get_page(page)

    # Récupérer le CodePrix par défaut (de l'entreprise)
    from API.tenant import entreprise_de
    code_prix_defaut = CodePrix.get_default(entreprise_de(request))

    # a. Récupérer le type_prix du client (si client sélectionné)
    client_selectionne = None
    type_prix_client = None
    if client_id:
        try:
            client_selectionne = clients.select_related('type_prix').get(id=client_id)
            type_prix_client = client_selectionne.type_prix
        except (Client.DoesNotExist, ValueError):
            client_id = ''

    # Fallback vers TypePrix par défaut si pas de client ou client sans type_prix
    if not type_prix_client:
        type_prix_client = TypePrix.get_default(entreprise_de(request))

    # c. Prix PrixProduit(produit, code_prix, type_prix) de TOUTE la page en une seule requête
    #    (avant : une requête par ligne affichée).
    prix_par_produit = {}
    if code_prix_defaut and type_prix_client:
        for pp in PrixProduit.objects.filter(
            produit_id__in={st.produit_id for st in stocks_page},
            code_prix=code_prix_defaut,
            type_prix=type_prix_client,
            is_active=True
        ).order_by('produit', 'code_prix__ordre', 'type_prix__ordre', 'pk'):
            prix_par_produit.setdefault(pp.produit_id, pp.prix)

    # Ajouter le prix et la valeur calculée pour chaque stock de la page
    for stock in stocks_page:
        # d. Si trouvé → utiliser ce prix
        prix_effectif = prix_par_produit.get(stock.produit_id)

        # e. Sinon → fallback vers produit.prixU
        if prix_effectif is None:
            prix_effectif = stock.produit.prixU

        stock.prix_effectif = prix_effectif
        stock.valeur = stock.quantity * prix_effectif if prix_effectif else 0
        # Equivalent en cartons (vide si le produit n'a pas de conditionnement)
        stock.unites_par_carton = stock.produit.get_unites_par_carton()
        stock.cartons_display = Produit.format_cartons(stock.quantity, stock.unites_par_carton)

    context = {
        'stocks': stocks_page,
        'entrepots': entrepots,
        'clients': clients,
        'selected_entrepot': entrepot_id,
        'selected_client': client_id,
        'client_selectionne': client_selectionne,
        'type_prix_utilise': type_prix_client,
        'hide_empty': hide_empty,
        'recherche': recherche,
        'type_entrepot': type_entrepot,
        'statut': statut,
        'compteurs': compteurs,
        'title': 'Stocks par Entrepôt',
        'currency': get_default_currency()
    }
    return render(request, 'frontoffice/page/stocks_list.html', context)


@login_required
def transferts_list(request):
    """Liste des transferts de stock : bons de transfert (chargement van...) ET transferts
    dépôt -> dépôt faits depuis Mouvements (StockMove 'TRANS' regroupés par référence).
    Limitée aux dépôts de l'entreprise de l'utilisateur (tous pour un superutilisateur)."""
    from API.models import SystemConfig
    from API.securite_encaissements import company_connectee

    if request.user.is_superuser:
        visibles = Warehouse.objects.all()
    else:
        visibles = SystemConfig.warehouses_of(company_connectee(request))
    visibles_ids = set(visibles.values_list('id', flat=True))

    transferts = TransfertStock.objects.select_related(
        'entrepot_source',
        'entrepot_destination',
        'demandeur',
        'valideur'
    ).prefetch_related('lignes__produit').filter(entrepot_source_id__in=visibles_ids)

    # Filtres (une valeur invalide est ignorée : jamais d'erreur 500)
    statut = (request.GET.get('statut') or '').strip()
    if statut not in dict(TransfertStock.STATUT_CHOICES):
        statut = ''
    if statut:
        transferts = transferts.filter(statut=statut)

    source_id = (request.GET.get('source') or '').strip()
    if not source_id.isdigit():
        source_id = ''
    if source_id:
        transferts = transferts.filter(entrepot_source_id=source_id)

    dest_id = (request.GET.get('destination') or '').strip()
    if not dest_id.isdigit():
        dest_id = ''
    if dest_id:
        transferts = transferts.filter(entrepot_destination_id=dest_id)

    elements = []
    for t in transferts:
        lignes = list(t.lignes.all())
        elements.append({
            'id': f't{t.id}', 'pk': t.id, 'numero': t.numero, 'date': t.date_creation, 'origine': 'Bon de transfert',
            'source_code': t.entrepot_source.code, 'dest_code': t.entrepot_destination.code,
            'nb_lignes': len(lignes), 'nb_produits': sum(l.quantite for l in lignes),
            'demandeur': t.demandeur.username if t.demandeur else '', 'statut': t.statut,
            'notes': t.notes,
            'lignes': [{'reference': l.produit.reference, 'designation': l.produit.designation,
                        'quantite': l.quantite, 'unite': l.produit.get_unite_mesure_display(),
                        'quantite_recue': l.quantite_recue, 'notes': l.notes} for l in lignes],
        })

    # Transferts faits depuis Mouvements (déjà validés : le stock a bougé)
    if not statut or statut == 'valide':
        numeros_bons = set(TransfertStock.objects.values_list('numero', flat=True))
        moves = (StockMove.objects.filter(source='TRANS', warehouse_id__in=visibles_ids)
                 .exclude(ref_id__in=numeros_bons).select_related('produit', 'warehouse').order_by('id'))
        groupes = {}
        attente = {}   # anciens transferts sans référence : sortie suivie de son entrée (même produit)
        for m in moves:
            if m.ref_id:
                cle = m.ref_id
            elif m.delta < 0:
                cle = f'#{m.id}'
                attente[m.produit_id] = cle
            else:
                cle = attente.pop(m.produit_id, f'#{m.id}')
            groupes.setdefault(cle, []).append(m)
        for cle, mvts in groupes.items():
            sorties = [m for m in mvts if m.delta < 0]
            entrees = [m for m in mvts if m.delta > 0]
            src = sorted({m.warehouse.code for m in sorties if m.warehouse})
            dst = sorted({m.warehouse.code for m in entrees if m.warehouse})
            src_ids = {m.warehouse_id for m in sorties}
            dst_ids = {m.warehouse_id for m in entrees}
            if source_id and str(source_id) not in {str(i) for i in src_ids}:
                continue
            if dest_id and str(dest_id) not in {str(i) for i in dst_ids}:
                continue
            base = sorties or entrees
            elements.append({
                'id': f'm{mvts[0].id}', 'numero': cle if not cle.startswith('#') else f'Mouvement {cle}',
                'date': min(m.date for m in mvts), 'origine': 'Mouvements',
                'source_code': ', '.join(src) or '-', 'dest_code': ', '.join(dst) or '-',
                'nb_lignes': len(base), 'nb_produits': sum(abs(m.delta) for m in base),
                'demandeur': '', 'statut': 'valide', 'notes': '',
                'lignes': [{'reference': m.produit.reference, 'designation': m.produit.designation,
                            'quantite': abs(m.delta), 'unite': m.produit.get_unite_mesure_display(),
                            'quantite_recue': None, 'notes': m.note} for m in base],
            })

    elements.sort(key=lambda e: e['date'], reverse=True)

    # Pagination
    paginator = Paginator(elements, 20)
    page = request.GET.get('page', 1)
    transferts_page = paginator.get_page(page)

    entrepots = visibles.order_by('code')

    context = {
        'transferts': transferts_page,
        'entrepots': entrepots,
        'statut_filter': statut,
        'source_filter': source_id,
        'dest_filter': dest_id,
        'title': 'Liste des Transferts'
    }
    return render(request, 'frontoffice/page/transferts_list.html', context)


@login_required
class _ChargementRefuse(Exception):
    """Chargement de van refusé : message destiné à l'utilisateur (ce qu'il doit corriger)."""


def _charger_van_atomique(request, company, van_id, source_id, produits_text):
    """Crée ET valide le transfert de chargement en une seule transaction.
    Avant : le transfert était créé, puis la validation échouait (stock insuffisant...) et un
    bon « Brouillon » restait en base sans écran pour le supprimer. Maintenant, sur refus,
    rien n'est enregistré et le message dit quoi corriger."""
    from django.core.exceptions import ValidationError
    from django.db import transaction
    from API.stock_utils import message_erreur, stock_depot

    entrepots = _filtre_entreprise(request, Warehouse.objects.filter(is_active=True))
    van = entrepots.filter(pk=van_id).first() if str(van_id).isdigit() else None
    source = entrepots.filter(pk=source_id).first() if str(source_id).isdigit() else None
    if van is None or source is None:
        return {'success': False, 'message': "Van ou dépôt de départ introuvable : choisissez-les à nouveau dans les listes."}
    if van.pk == source.pk:
        return {'success': False, 'message': "Le dépôt de départ et le van doivent être différents."}

    produits_qs = _filtre_entreprise(request, Produit.objects.filter(is_active=True))
    demandes = {}   # produit_id -> [produit, quantité totale]
    erreurs = []
    for num, line in enumerate(produits_text.strip().splitlines(), start=1):
        if not line.strip():
            continue
        morceaux = [m.strip() for m in line.split(',')]
        if len(morceaux) != 2 or not morceaux[0]:
            erreurs.append(f"ligne {num} « {line.strip()} » : format attendu « référence,quantité »")
            continue
        ref, qte = morceaux
        produit = produits_qs.filter(reference__iexact=ref).first()
        if produit is None:
            erreurs.append(f"ligne {num} : produit « {ref} » introuvable (vérifiez la référence)")
            continue
        try:
            q = int(qte)
        except ValueError:
            q = 0
        if q <= 0:
            erreurs.append(f"ligne {num} : quantité « {qte} » invalide pour {produit.designation} (nombre entier supérieur à 0)")
            continue
        demandes.setdefault(produit.pk, [produit, 0])[1] += q
    if erreurs:
        return {'success': False, 'message': "Chargement non enregistré. Corrigez : " + " ; ".join(erreurs) + "."}
    if not demandes:
        return {'success': False, 'message': 'Veuillez ajouter au moins un produit'}

    # Contrôle du stock du dépôt de départ AVANT toute écriture : un message par produit
    manques = []
    for produit, q in demandes.values():
        dispo = stock_depot(produit, source)
        if q > dispo:
            manques.append(f"Stock insuffisant dans {source.name} pour {produit.designation} : "
                           f"disponible {dispo}, demandé {q}")
    if manques:
        return {'success': False, 'message': " ; ".join(manques) + ". Pour corriger : réduisez la quantité à charger "
                "(au plus le stock disponible), choisissez un autre dépôt de départ, ou réapprovisionnez "
                "le dépôt (achat / transfert) puis recommencez. Rien n'a été enregistré."}

    try:
        with transaction.atomic():
            transfert = TransfertStock.objects.create(
                company=company,
                entrepot_source=source,
                entrepot_destination=van,
                demandeur=request.user,
                notes='Chargement van créé via interface rapide'
            )
            for produit, q in demandes.values():
                LigneTransfertStock.objects.create(transfert=transfert, produit=produit, quantite=q)
            transfert.valider(request.user)   # ValidationError -> tout est annulé (aucun brouillon)
    except ValidationError as e:
        return {'success': False, 'message': f"Chargement non enregistré : {message_erreur(e)}. "
                "Corrigez les quantités ou le dépôt de départ puis recommencez."}
    except Exception:
        import logging
        logging.getLogger(__name__).exception('Chargement van impossible')
        return {'success': False, 'message': "Le chargement n'a pas pu être enregistré (rien n'a été modifié). "
                "Réessayez ; si le problème continue, contactez l'administrateur."}
    return {'success': True, 'message': f'Transfert {transfert.numero} créé et validé avec succès!',
            'transfert_numero': transfert.numero, 'lignes_count': len(demandes)}


def charger_van(request):
    """Formulaire pour charger un van rapidement"""
    from django.http import JsonResponse

    # Récupérer la company de l'utilisateur
    company = getattr(request, 'company', None)

    if request.method == 'POST':
        van_id = request.POST.get('van')
        source_id = request.POST.get('entrepot_source')
        produits_text = request.POST.get('produits', '')
        is_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest'

        # Validation des champs requis
        if not van_id or not source_id:
            error_msg = 'Veuillez sélectionner un van et un entrepôt source'
            if is_ajax:
                return JsonResponse({'success': False, 'message': error_msg}, status=400)
            messages.error(request, error_msg)
            return redirect('charger_van')

        if not produits_text or not produits_text.strip():
            error_msg = 'Veuillez ajouter au moins un produit'
            if is_ajax:
                return JsonResponse({'success': False, 'message': error_msg}, status=400)
            messages.error(request, error_msg)
            return redirect('charger_van')

        resultat = _charger_van_atomique(request, company, van_id, source_id, produits_text)
        if is_ajax:
            return JsonResponse(resultat, status=200 if resultat['success'] else 400)
        if resultat['success']:
            messages.success(request, resultat['message'])
            return redirect('transferts_list')
        messages.error(request, resultat['message'])
        return redirect('charger_van')

    # GET - afficher le formulaire
    # Filtrer par company si disponible (inclure aussi les entrepôts sans company)
    from django.db.models import Q
    vans_qs = Warehouse.objects.filter(code__icontains='van', is_active=True)
    sources_qs = Warehouse.objects.exclude(code__icontains='van').filter(is_active=True)

    if company:
        # Afficher les entrepôts de la company de l'utilisateur + ceux sans company
        vans_qs = vans_qs.filter(Q(company=company) | Q(company__isnull=True))
        sources_qs = sources_qs.filter(Q(company=company) | Q(company__isnull=True))
    elif request.user.is_superuser:
        # Superuser sans company: afficher tous les entrepôts
        pass  # Pas de filtre supplémentaire
    else:
        # Utilisateur normal sans company: afficher les entrepôts sans company + tous (pour éviter liste vide)
        # Note: En production, vous voudrez peut-être restreindre cela
        pass  # Afficher tous les entrepôts pour éviter la liste vide

    vans = vans_qs.order_by('code')
    sources = sources_qs.order_by('code')

    context = {
        'vans': vans,
        'sources': sources,
        'title': 'Charger un Van',
        'currency': get_default_currency()
    }
    return render(request, 'frontoffice/page/charger_van.html', context)


def annuler_transfert(request, pk):
    """Annule un bon de transfert resté en BROUILLON (aucun stock n'a bougé).
    Un transfert validé n'est pas annulable ici : son stock a déjà été déplacé."""
    from django.http import JsonResponse
    from API.models import SystemConfig
    from API.securite_encaissements import company_connectee
    if request.method != 'POST':
        return JsonResponse({'success': False, 'message': 'Action non autorisée.'}, status=405)
    if request.user.is_superuser:
        visibles = Warehouse.objects.all()
    else:
        visibles = SystemConfig.warehouses_of(company_connectee(request))
    t = TransfertStock.objects.filter(pk=pk, entrepot_source__in=visibles).first()
    if t is None:
        return JsonResponse({'success': False, 'message': 'Transfert introuvable (déjà supprimé ?). Actualisez la liste.'}, status=404)
    if t.statut != 'brouillon':
        return JsonResponse({'success': False, 'message': f"Le transfert {t.numero} est « {t.get_statut_display()} » : "
                             "seul un transfert en brouillon peut être annulé ici (le stock d'un transfert validé a déjà été déplacé)."},
                            status=400)
    motif = (request.POST.get('motif') or '').strip()[:500] or 'Brouillon annulé depuis la liste des transferts'
    t.annuler(request.user, motif)
    try:
        log_event(request, 'transfert.annuler', target=t, metadata={'id': t.id, 'numero': t.numero})
    except Exception:
        pass
    return JsonResponse({'success': True, 'message': f'Transfert {t.numero} annulé (aucun stock déplacé).'})


@login_required
def stock_dashboard(request):
    """Tableau de bord des stocks par van"""
    from datetime import datetime, timedelta
    from django.db.models import Sum
    from API.models import StockMove

    # Récupérer les filtres
    selected_date = request.GET.get('date')
    selected_van = request.GET.get('van', '')
    selected_date_obj = None

    if selected_date:
        try:
            selected_date_obj = datetime.strptime(selected_date, '%Y-%m-%d').date()
        except ValueError:
            selected_date_obj = None

    # Récupérer tous les vans
    vans_query = Warehouse.objects.filter(
        code__istartswith='van',
        is_active=True
    ).prefetch_related('stocks__produit').order_by('code')

    # Filtrer par van si spécifié
    if selected_van:
        vans = vans_query.filter(code__iexact=selected_van)
    else:
        vans = vans_query

    # Statistiques par van
    van_stats = []
    for van in vans:
        stocks = van.stocks.select_related('produit').filter(produit__is_active=True)

        # Si une date est sélectionnée, calculer le stock à cette date
        if selected_date_obj:
            stocks_data = []
            # Mouvements DE CE VAN après la date choisie, par produit (une requête par van).
            # Avant : les mouvements du produit dans TOUS les dépôts étaient soustraits.
            apres_par_produit = dict(
                StockMove.objects.filter(warehouse=van, date__date__gt=selected_date_obj)
                .values('produit_id').annotate(total=Sum('delta')).values_list('produit_id', 'total'))
            for stock in stocks:
                mouvements_apres = apres_par_produit.get(stock.produit_id) or 0

                # Stock à la date = stock actuel - mouvements après cette date
                qty_at_date = stock.quantity - mouvements_apres

                stocks_data.append({
                    'produit': stock.produit,
                    'quantity': qty_at_date,
                    'quantity_actuel': stock.quantity
                })

            total_produits = len([s for s in stocks_data if s['quantity'] > 0])
            total_quantite = sum(s['quantity'] for s in stocks_data if s['quantity'] > 0)
            valeur_stock = sum(s['quantity'] * s['produit'].prixU for s in stocks_data if s['quantity'] > 0)
            stocks_alertes = [s for s in stocks_data if s['quantity'] > 0 and s['quantity'] <= s['produit'].seuil_alerte]
            display_stocks = stocks_data[:10]
        else:
            # Comme pour une date choisie : on compte les produits réellement présents
            # dans le van, et on les affiche avant les lignes vides.
            stocks = list(stocks)
            presents = [s for s in stocks if s.quantity > 0]
            total_produits = len(presents)
            total_quantite = sum(s.quantity for s in presents)
            valeur_stock = sum(s.quantity * s.produit.prixU for s in presents)
            stocks_alertes = [s for s in presents if s.quantity <= s.produit.seuil_alerte]
            display_stocks = sorted(stocks, key=lambda s: (s.quantity <= 0, s.produit.reference))[:10]

        # Trouver le livreur associé
        livreur = LivreurDistribution.objects.filter(entrepot=van).first()

        van_stats.append({
            'van': van,
            'livreur': livreur,
            'total_produits': total_produits,
            'total_quantite': total_quantite,
            'valeur_stock': valeur_stock,
            'stocks': display_stocks,
            'nb_alertes': len(stocks_alertes)
        })

    # Liste complète des vans pour le select (même si filtré)
    all_vans = Warehouse.objects.filter(
        code__istartswith='van',
        is_active=True
    ).order_by('code')

    # Préparer les options du select avec les livreurs
    van_options = []
    for v in all_vans:
        livreur = LivreurDistribution.objects.filter(entrepot=v).first()
        van_options.append({
            'van': v,
            'livreur': livreur
        })

    context = {
        'van_stats': van_stats,
        'van_options': van_options,
        'title': 'Tableau de Bord des Vans',
        'currency': get_default_currency(),
        'selected_date': selected_date_obj,
        'selected_van': selected_van
    }
    return render(request, 'frontoffice/page/stock_dashboard.html', context)


@login_required
def commandes_clients_mobile(request):
    """Interface de gestion des commandes clients depuis l'application mobile"""
    from API.distribution_models import LivreurDistribution

    context = {
        'title': 'Commandes Clients Mobile',
        'currency': get_default_currency()
    }
    return render(request, 'frontoffice/page/commandes_clients_mobile.html', context)


@login_required
def visites_clients_page(request):
    """Render the master page - JavaScript will load the visites clients content based on URL"""
    return render(request, 'frontoffice/master_page.html')


@login_required
def promotions_page(request):
    """Page de gestion des promotions"""
    # Render the master page - JavaScript will load the promotions content based on URL
    return render(request, 'frontoffice/master_page.html')
