from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status
from rest_framework.permissions import IsAuthenticated, AllowAny
from rest_framework.authentication import SessionAuthentication, BasicAuthentication
from django.http import HttpResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.utils.decorators import method_decorator
import pandas as pd
import io
import csv
from decimal import Decimal
from .models import Produit, Categorie, Fournisseur, Client, Secteur, Currency, CodePrix, TypePrix, PrixProduit
from django.db import transaction
from django.db.models import F, Q
from .tenant import entreprise_de, filtrer
from .stock_utils import appliquer_mouvement, message_erreur


def _visibles(model, company):
    """Enregistrements visibles par l'entreprise : les siens + les anciens sans entreprise.
    company None (superutilisateur sans entreprise) : tous."""
    if company is None:
        return model.objects.all()
    return model.objects.filter(Q(company=company) | Q(company__isnull=True))


def _trouver(model, company, **filtres):
    """Comme model.objects.get(**filtres), mais limité à l'entreprise (son propre enregistrement
    passe avant un ancien enregistrement partagé). Avant : recherche dans TOUTES les entreprises,
    et l'import écrasait la fiche d'une autre entreprise portant le même nom."""
    obj = _visibles(model, company).filter(**filtres).order_by(F('company').asc(nulls_last=True)).first()
    if obj is None:
        raise model.DoesNotExist
    return obj


def _message_ligne(exc):
    """Message lisible pour une ligne d'import refusée (jamais le texte technique de la base)."""
    from django.core.exceptions import ValidationError as DjangoValidationError
    from django.db import IntegrityError
    if isinstance(exc, DjangoValidationError):
        return message_erreur(exc)
    if isinstance(exc, IntegrityError):
        txt = str(exc).lower()
        if 'code_barre' in txt:
            return 'Ce code-barres est déjà utilisé par un autre produit : corrigez-le ou laissez-le vide.'
        if 'reference' in txt:
            return 'Cette référence est déjà utilisée : corrigez-la.'
        if 'categorie' in txt:
            return 'Catégorie manquante ou introuvable : indiquez une catégorie existante.'
        if 'not null' in txt:
            return 'Une valeur obligatoire est vide : complétez la ligne.'
        return 'Doublon : un enregistrement identique existe déjà. Corrigez la ligne.'
    if isinstance(exc, (ValueError, TypeError, ArithmeticError)):
        return 'Valeur invalide dans la ligne : vérifiez les nombres et les dates.'
    return 'Ligne non importée : vérifiez ses valeurs.'


class CsrfExemptSessionAuthentication(SessionAuthentication):
    """Session authentication sans vérification CSRF"""
    def enforce_csrf(self, request):
        return  # Ne pas vérifier le CSRF


@method_decorator(csrf_exempt, name='dispatch')
class ImportPreviewView(APIView):
    """
    Prévisualisation d'un fichier d'import avant traitement
    """
    authentication_classes = [CsrfExemptSessionAuthentication, BasicAuthentication]
    permission_classes = [IsAuthenticated]

    def post(self, request):
        try:
            file = request.FILES.get('file')
            import_type = request.POST.get('type', 'products')

            if not file:
                return Response({'error': 'Aucun fichier fourni'}, status=status.HTTP_400_BAD_REQUEST)

            # Lire le fichier selon le type
            if file.name.endswith('.csv'):
                # Lire le contenu brut
                content = file.read()
                # Essayer différents encodages
                for encoding in ['utf-8-sig', 'utf-8', 'latin-1', 'cp1252']:
                    try:
                        text = content.decode(encoding)
                        df = pd.read_csv(io.StringIO(text), sep=None, engine='python')
                        break
                    except (UnicodeDecodeError, pd.errors.ParserError):
                        continue
                else:
                    return Response({'error': 'Impossible de décoder le fichier CSV'}, status=status.HTTP_400_BAD_REQUEST)
            elif file.name.endswith(('.xlsx', '.xls')):
                # Pour Excel, lire directement depuis le fichier uploadé
                file.seek(0)
                df = pd.read_excel(file, engine='openpyxl')
            else:
                return Response({'error': 'Format de fichier non supporté'}, status=status.HTTP_400_BAD_REQUEST)

            # Remplacer les NaN par des chaînes vides
            df = df.fillna('')

            # Enrichir les données pour les pricelists avec le nom de l'article
            company = entreprise_de(request)
            if import_type == 'pricelists':
                # Ajouter une colonne pour le nom de l'article
                designations = []
                for idx, row in df.iterrows():
                    code_article = str(row.get('code_article', '')).strip() if row.get('code_article') else ''
                    reference = str(row.get('reference', '')).strip() if row.get('reference') else ''

                    # Chercher le produit par code_barre ou référence
                    produit = None
                    if code_article:
                        try:
                            produit = _trouver(Produit, company, code_barre=code_article)
                        except Produit.DoesNotExist:
                            pass

                    if not produit and reference:
                        try:
                            produit = _trouver(Produit, company, reference=reference)
                        except Produit.DoesNotExist:
                            pass

                    # Ajouter la désignation ou un message si produit non trouvé
                    if produit:
                        designations.append(produit.designation)
                    else:
                        designations.append('⚠️ Produit introuvable')

                # Insérer la colonne "nom_article" après la colonne code_article/reference
                df.insert(1, 'nom_article', designations)

            # Convertir en format JSON
            headers = df.columns.tolist()
            rows = df.to_dict('records')

            return Response({
                'headers': headers,
                'rows': rows,
                'count': len(rows)
            })

        except Exception as e:
            return Response({'error': str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


@method_decorator(csrf_exempt, name='dispatch')
class ImportExecuteView(APIView):
    """
    Exécution de l'import de données
    """
    authentication_classes = [CsrfExemptSessionAuthentication, BasicAuthentication]
    permission_classes = [IsAuthenticated]

    def post(self, request):
        try:
            file = request.FILES.get('file')
            import_type = request.POST.get('type', 'products')

            if not file:
                return Response({'error': 'Aucun fichier fourni'}, status=status.HTTP_400_BAD_REQUEST)

            # Lire le fichier
            if file.name.endswith('.csv'):
                # Lire le contenu brut
                content = file.read()
                # Essayer différents encodages
                for encoding in ['utf-8-sig', 'utf-8', 'latin-1', 'cp1252']:
                    try:
                        text = content.decode(encoding)
                        df = pd.read_csv(io.StringIO(text), sep=None, engine='python')
                        break
                    except (UnicodeDecodeError, pd.errors.ParserError):
                        continue
                else:
                    return Response({'error': 'Impossible de décoder le fichier CSV'}, status=status.HTTP_400_BAD_REQUEST)
            elif file.name.endswith(('.xlsx', '.xls')):
                # Pour Excel, lire directement depuis le fichier uploadé
                file.seek(0)
                df = pd.read_excel(file, engine='openpyxl')
            else:
                return Response({'error': 'Format de fichier non supporté'}, status=status.HTTP_400_BAD_REQUEST)

            # Remplacer les NaN par des chaînes vides
            df = df.fillna('')

            # Récupérer la company de l'utilisateur
            company = entreprise_de(request)

            # Traiter selon le type
            if import_type == 'products':
                result = self.import_products(df, request.user, company)
            elif import_type == 'categories':
                result = self.import_categories(df, request.user, company)
            elif import_type == 'fournisseurs':
                result = self.import_fournisseurs(df, request.user, company)
            elif import_type == 'clients':
                result = self.import_clients(df, request.user, company)
            elif import_type == 'pricelists':
                result = self.import_pricelists(df, request.user, company)
            elif import_type == 'solde_client':
                result = self.import_solde_client(df, request.user, company)
            else:
                return Response({'error': 'Type d\'import non supporté'}, status=status.HTTP_400_BAD_REQUEST)

            return Response(result)

        except Exception as e:
            return Response({'error': str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    def import_products(self, df, user, company=None):
        """Importer des produits"""
        created = 0
        updated = 0
        skipped = 0
        errors = []
        depot = None   # dépôt qui reçoit la quantité importée (dépôt par défaut, créé si besoin)

        with transaction.atomic():
            for idx, row in df.iterrows():
                try:
                    # Vérifier les champs requis
                    if not row.get('reference') or not str(row.get('reference')).strip():
                        errors.append({'row': idx + 2, 'message': 'Référence manquante'})
                        skipped += 1
                        continue

                    if not row.get('designation') or not str(row.get('designation')).strip():
                        errors.append({'row': idx + 2, 'message': 'Désignation manquante'})
                        skipped += 1
                        continue

                    if not row.get('prixU'):
                        errors.append({'row': idx + 2, 'message': 'Prix manquant'})
                        skipped += 1
                        continue

                    try:
                        prix = Decimal(str(row['prixU']))
                        if prix <= 0:
                            raise ValueError('Le prix doit être positif')
                    except (ValueError, Exception) as e:
                        errors.append({'row': idx + 2, 'message': f'Prix invalide: {str(e)}'})
                        skipped += 1
                        continue

                    # Préparer les données
                    data = {
                        'reference': str(row['reference']).strip(),
                        'designation': str(row['designation']).strip(),
                        'prixU': prix,
                    }

                    # Assigner la company
                    if company:
                        data['company'] = company

                    # Champs optionnels
                    # Code-barres : vide -> NULL (plusieurs produits sans code-barres possibles).
                    # Excel lit souvent les codes numériques en float (1234567890123.0).
                    cb = row.get('code_barre')
                    if isinstance(cb, float) and cb.is_integer():
                        cb = int(cb)
                    cb = str(cb).strip() if cb not in (None, '') else ''
                    if cb:
                        data['code_barre'] = cb

                    if row.get('description'):
                        data['description'] = str(row['description']).strip()

                    # Quantité : elle entre dans le stock du dépôt par défaut (mouvement de
                    # stock), Produit.quantite étant le total des dépôts.
                    qte_import = None
                    if row.get('quantite') not in (None, ''):
                        try:
                            qte_import = int(float(row['quantite']))
                        except (TypeError, ValueError):
                            errors.append({'row': idx + 2, 'message': 'Quantité invalide « %s » : indiquez un nombre entier.' % row.get('quantite')})
                            skipped += 1
                            continue
                        if qte_import < 0:
                            errors.append({'row': idx + 2, 'message': 'Quantité négative : indiquez une quantité positive ou 0.'})
                            skipped += 1
                            continue

                    # Accepter stock_min OU seuil_alerte
                    if row.get('stock_min') or row.get('seuil_alerte'):
                        try:
                            val = row.get('seuil_alerte') or row.get('stock_min')
                            data['seuil_alerte'] = int(float(val))
                        except:
                            pass

                    # Accepter stock_max OU seuil_critique
                    if row.get('stock_max') or row.get('seuil_critique'):
                        try:
                            val = row.get('seuil_critique') or row.get('stock_max')
                            data['seuil_critique'] = int(float(val))
                        except:
                            pass

                    if row.get('unite_mesure'):
                        data['unite_mesure'] = str(row['unite_mesure']).strip()

                    # Gérer la catégorie
                    if row.get('categorie'):
                        cat_name = str(row['categorie']).strip()
                        try:
                            categorie = _trouver(Categorie, company, nom__iexact=cat_name)
                            data['categorie'] = categorie
                        except Categorie.DoesNotExist:
                            errors.append({'row': idx + 2, 'message': f'Catégorie "{cat_name}" introuvable'})

                    # Gérer le fournisseur
                    if row.get('fournisseur'):
                        fournisseur_name = str(row['fournisseur']).strip()
                        try:
                            fournisseur = _trouver(Fournisseur, company, libelle__iexact=fournisseur_name)
                            data['fournisseur'] = fournisseur
                        except Fournisseur.DoesNotExist:
                            errors.append({'row': idx + 2, 'message': f'Fournisseur "{fournisseur_name}" introuvable'})

                    # Créer ou mettre à jour le produit. Savepoint par ligne : une ligne en
                    # erreur n'annule pas les lignes déjà importées (et les compteurs
                    # renvoyés correspondent à la base).
                    with transaction.atomic():
                        produit = _visibles(Produit, company).filter(reference=data['reference']).order_by(
                            F('company').asc(nulls_last=True)).first()
                        if produit is None and 'categorie' not in data:
                            if not row.get('categorie'):
                                errors.append({'row': idx + 2, 'message': 'Catégorie manquante : indiquez la catégorie du produit.'})
                            skipped += 1
                            continue
                        if produit is not None:
                            for key, value in data.items():
                                if key == 'company' and produit.company_id is None:
                                    continue   # ancien enregistrement partagé : il reste à toutes les entreprises
                                setattr(produit, key, value)
                            produit.save()
                            is_created = False
                        else:
                            produit = Produit.objects.create(**data)
                            is_created = True

                        if qte_import is not None:
                            # Total visé = quantité du fichier : l'écart entre dans le dépôt par défaut.
                            delta = qte_import if is_created else qte_import - int(produit.quantite or 0)
                            if delta:
                                if depot is None:
                                    from .models import SystemConfig
                                    depot = SystemConfig.ensure_default_warehouse(company)
                                appliquer_mouvement(produit, depot, delta, 'CORR',
                                                    note='Import produits (quantité du fichier)',
                                                    ref_id=f'import-{produit.pk}', user=user)

                    if is_created:
                        created += 1
                    else:
                        updated += 1

                except Exception as e:
                    errors.append({'row': idx + 2, 'message': _message_ligne(e)})
                    skipped += 1

        return {
            'stats': {
                'created': created,
                'updated': updated,
                'skipped': skipped,
                'total': len(df)
            },
            'errors': errors
        }

    def import_categories(self, df, user, company=None):
        """Importer des catégories"""
        created = 0
        updated = 0
        skipped = 0
        errors = []

        with transaction.atomic():
            for idx, row in df.iterrows():
                try:
                    # Savepoint par ligne : une ligne en erreur n'annule pas les autres.
                    with transaction.atomic():
                        # Vérifier les champs requis
                        if not row.get('nom') or not str(row.get('nom')).strip():
                            errors.append({'row': idx + 2, 'message': 'Nom manquant'})
                            skipped += 1
                            continue

                        # Préparer les données
                        data = {
                            'nom': str(row['nom']).strip(),
                        }

                        # Assigner la company
                        if company:
                            data['company'] = company

                        # Champs optionnels
                        if row.get('description'):
                            data['description'] = str(row['description']).strip()

                        if row.get('couleur'):
                            data['couleur'] = str(row['couleur']).strip()

                        if row.get('icone'):
                            data['icone'] = str(row['icone']).strip()

                        # Gérer la catégorie parente
                        if row.get('parent'):
                            parent_name = str(row['parent']).strip()
                            try:
                                parent = _trouver(Categorie, company, nom__iexact=parent_name)
                                data['parent'] = parent
                            except Categorie.DoesNotExist:
                                errors.append({'row': idx + 2, 'message': f'Catégorie parente "{parent_name}" introuvable'})

                        # Créer ou mettre à jour la catégorie
                        # Chercher d'abord si existe (case insensitive)
                        try:
                            categorie = _trouver(Categorie, company, nom__iexact=data['nom'])
                            # Mettre à jour
                            for key, value in data.items():
                                if key == 'company' and categorie.company_id is None:
                                    continue   # ancien enregistrement partagé : il reste à toutes les entreprises
                                setattr(categorie, key, value)
                            categorie.save()
                            is_created = False
                        except Categorie.DoesNotExist:
                            # Créer
                            categorie = Categorie.objects.create(**data)
                            is_created = True

                        if is_created:
                            created += 1
                        else:
                            updated += 1

                except Exception as e:
                    errors.append({'row': idx + 2, 'message': str(e)})
                    skipped += 1

        return {
            'stats': {
                'created': created,
                'updated': updated,
                'skipped': skipped,
                'total': len(df)
            },
            'errors': errors
        }

    def import_fournisseurs(self, df, user, company=None):
        """Importer des fournisseurs"""
        created = 0
        updated = 0
        skipped = 0
        errors = []

        with transaction.atomic():
            for idx, row in df.iterrows():
                try:
                    # Savepoint par ligne : une ligne en erreur n'annule pas les autres.
                    with transaction.atomic():
                        # Vérifier les champs requis
                        if not row.get('libelle') or not str(row.get('libelle')).strip():
                            errors.append({'row': idx + 2, 'message': 'Libellé manquant'})
                            skipped += 1
                            continue

                        # Préparer les données
                        data = {
                            'libelle': str(row['libelle']).strip(),
                        }

                        # Assigner la company
                        if company:
                            data['company'] = company

                        # Champs optionnels
                        if row.get('telephone'):
                            data['telephone'] = str(row['telephone']).strip()

                        if row.get('email'):
                            data['email'] = str(row['email']).strip()

                        if row.get('adresse'):
                            data['adresse'] = str(row['adresse']).strip()

                        if row.get('nif'):
                            data['nif'] = str(row['nif']).strip()

                        if row.get('nis'):
                            data['nis'] = str(row['nis']).strip()

                        if row.get('ai'):
                            data['ai'] = str(row['ai']).strip()

                        if row.get('rc'):
                            data['rc'] = str(row['rc']).strip()

                        # Créer ou mettre à jour le fournisseur
                        try:
                            fournisseur = _trouver(Fournisseur, company, libelle__iexact=data['libelle'])
                            # Mettre à jour
                            for key, value in data.items():
                                if key == 'company' and fournisseur.company_id is None:
                                    continue   # ancien enregistrement partagé : il reste à toutes les entreprises
                                setattr(fournisseur, key, value)
                            fournisseur.save()
                            is_created = False
                        except Fournisseur.DoesNotExist:
                            # Créer
                            fournisseur = Fournisseur.objects.create(**data)
                            is_created = True

                        if is_created:
                            created += 1
                        else:
                            updated += 1

                except Exception as e:
                    errors.append({'row': idx + 2, 'message': str(e)})
                    skipped += 1

        return {
            'stats': {
                'created': created,
                'updated': updated,
                'skipped': skipped,
                'total': len(df)
            },
            'errors': errors
        }

    def import_clients(self, df, user, company=None):
        """Importer des clients"""
        created = 0
        updated = 0
        skipped = 0
        errors = []

        with transaction.atomic():
            for idx, row in df.iterrows():
                try:
                    # Savepoint par ligne : une ligne en erreur n'annule pas les autres.
                    with transaction.atomic():
                        # Vérifier les champs requis
                        if not row.get('nom') or not str(row.get('nom')).strip():
                            errors.append({'row': idx + 2, 'message': 'Nom manquant'})
                            skipped += 1
                            continue

                        # Préparer les données
                        data = {
                            'nom': str(row['nom']).strip(),
                        }

                        # Assigner la company
                        if company:
                            data['company'] = company

                        # Champs optionnels
                        if row.get('prenom'):
                            data['prenom'] = str(row['prenom']).strip()

                        if row.get('telephone'):
                            data['telephone'] = str(row['telephone']).strip()

                        if row.get('email'):
                            data['email'] = str(row['email']).strip()

                        if row.get('adresse'):
                            data['adresse'] = str(row['adresse']).strip()

                        if row.get('lat'):
                            try:
                                data['lat'] = float(row['lat'])
                            except:
                                pass

                        if row.get('lng'):
                            try:
                                data['lng'] = float(row['lng'])
                            except:
                                pass

                        if row.get('nif'):
                            data['nif'] = str(row['nif']).strip()

                        if row.get('nis'):
                            data['nis'] = str(row['nis']).strip()

                        if row.get('ai'):
                            data['ai'] = str(row['ai']).strip()

                        if row.get('rc'):
                            data['rc'] = str(row['rc']).strip()

                        # Gérer le secteur
                        if row.get('secteur'):
                            secteur_name = str(row['secteur']).strip()
                            try:
                                secteur = _trouver(Secteur, company, nom__iexact=secteur_name)
                                data['secteur'] = secteur
                            except Secteur.DoesNotExist:
                                errors.append({'row': idx + 2, 'message': f'Secteur "{secteur_name}" introuvable'})

                        # Créer ou mettre à jour le client (basé sur nom + prénom pour unicité)
                        prenom = data.get('prenom', '')
                        try:
                            client = _trouver(Client, company, nom__iexact=data['nom'], prenom__iexact=prenom)
                            # Mettre à jour
                            for key, value in data.items():
                                if key == 'company' and client.company_id is None:
                                    continue   # ancien enregistrement partagé : il reste à toutes les entreprises
                                setattr(client, key, value)
                            client.save()
                            is_created = False
                        except Client.DoesNotExist:
                            # Créer
                            client = Client.objects.create(**data)
                            is_created = True

                        if is_created:
                            created += 1
                        else:
                            updated += 1

                except Exception as e:
                    errors.append({'row': idx + 2, 'message': str(e)})
                    skipped += 1

        return {
            'stats': {
                'created': created,
                'updated': updated,
                'skipped': skipped,
                'total': len(df)
            },
            'errors': errors
        }

    def import_pricelists(self, df, user, company=None):
        """Importer une liste de prix avec codes de prix"""
        created = 0
        updated = 0
        skipped = 0
        errors = []

        with transaction.atomic():
            for idx, row in df.iterrows():
                try:
                    # Savepoint par ligne : une ligne en erreur n'annule pas les autres.
                    with transaction.atomic():
                        # Vérifier les champs requis
                        code_article = str(row.get('code_article', '')).strip() if row.get('code_article') else ''
                        reference = str(row.get('reference', '')).strip() if row.get('reference') else ''

                        if not code_article and not reference:
                            errors.append({'row': idx + 2, 'message': 'Code article (code_barre) ou référence manquant'})
                            skipped += 1
                            continue

                        if not row.get('prix'):
                            errors.append({'row': idx + 2, 'message': 'Prix manquant'})
                            skipped += 1
                            continue

                        try:
                            prix = Decimal(str(row['prix']))
                            if prix <= 0:
                                raise ValueError('Le prix doit être positif')
                        except (ValueError, Exception) as e:
                            errors.append({'row': idx + 2, 'message': f'Prix invalide: {str(e)}'})
                            skipped += 1
                            continue

                        # Chercher le produit par code_barre (code_article) ou référence
                        produit = None
                        if code_article:
                            try:
                                produit = _trouver(Produit, company, code_barre=code_article)
                            except Produit.DoesNotExist:
                                pass

                        if not produit and reference:
                            try:
                                produit = _trouver(Produit, company, reference=reference)
                            except Produit.DoesNotExist:
                                pass

                        if not produit:
                            errors.append({'row': idx + 2, 'message': f'Produit "{code_article or reference}" introuvable'})
                            skipped += 1
                            continue

                        # Chercher le code de prix (STANDARD, AID, RAMADAN, etc.)
                        code_prix = None
                        if row.get('code_prix'):
                            code_prix_str = str(row['code_prix']).strip().upper()
                            try:
                                code_prix = _trouver(CodePrix, company, code__iexact=code_prix_str, is_active=True)
                            except CodePrix.DoesNotExist:
                                errors.append({'row': idx + 2, 'message': f'Code de prix "{code_prix_str}" introuvable. Utilisez STANDARD, AID, RAMADAN, etc.'})
                                skipped += 1
                                continue
                        else:
                            # Si pas de code prix spécifié, utiliser le code par défaut
                            code_prix = CodePrix.get_default(company)
                            if not code_prix:
                                errors.append({'row': idx + 2, 'message': 'Aucun code de prix par défaut configuré'})
                                skipped += 1
                                continue

                        # Chercher le type de prix (DETAIL, SUPERETTE, GROS, etc.)
                        type_prix = None
                        if row.get('type_prix'):
                            type_prix_str = str(row['type_prix']).strip().upper()
                            try:
                                type_prix = _trouver(TypePrix, company, code__iexact=type_prix_str, is_active=True)
                            except TypePrix.DoesNotExist:
                                errors.append({'row': idx + 2, 'message': f'Type de prix "{type_prix_str}" introuvable. Utilisez DETAIL, SUPERETTE, GROS, etc.'})
                                skipped += 1
                                continue
                        else:
                            # Si pas de type prix spécifié, utiliser le type par défaut
                            type_prix = TypePrix.get_default(company)
                            if not type_prix:
                                errors.append({'row': idx + 2, 'message': 'Aucun type de prix par défaut configuré'})
                                skipped += 1
                                continue

                        # Créer ou mettre à jour le prix du produit
                        prix_produit, is_created = PrixProduit.objects.update_or_create(
                            produit=produit,
                            code_prix=code_prix,
                            type_prix=type_prix,
                            defaults={
                                'prix': prix,
                                'is_active': True
                            }
                        )

                        if is_created:
                            created += 1
                        else:
                            updated += 1

                except Exception as e:
                    errors.append({'row': idx + 2, 'message': str(e)})
                    skipped += 1

        return {
            'stats': {
                'created': created,
                'updated': updated,
                'skipped': skipped,
                'total': len(df)
            },
            'errors': errors
        }

    def import_solde_client(self, df, user, company=None):
        """Importer le solde des clients"""
        created = 0
        updated = 0
        skipped = 0
        errors = []

        with transaction.atomic():
            for idx, row in df.iterrows():
                try:
                    # Savepoint par ligne : une ligne en erreur n'annule pas les autres.
                    with transaction.atomic():
                        # Vérifier les champs requis
                        client_id = str(row.get('client_id', '')).strip() if row.get('client_id') else ''
                        nom = str(row.get('nom', '')).strip() if row.get('nom') else ''
                        prenom = str(row.get('prenom', '')).strip() if row.get('prenom') else ''
                        telephone = str(row.get('telephone', '')).strip() if row.get('telephone') else ''

                        if not client_id and not nom:
                            errors.append({'row': idx + 2, 'message': 'Client ID ou Nom manquant'})
                            skipped += 1
                            continue

                        if not row.get('solde') and row.get('solde') != 0:
                            errors.append({'row': idx + 2, 'message': 'Solde manquant'})
                            skipped += 1
                            continue

                        try:
                            solde = Decimal(str(row['solde']))
                        except (ValueError, Exception) as e:
                            errors.append({'row': idx + 2, 'message': f'Solde invalide: {str(e)}'})
                            skipped += 1
                            continue

                        # Chercher le client par ID ou par nom/prénom
                        client = None
                        if client_id:
                            try:
                                client = _trouver(Client, company, id=int(client_id))
                            except (Client.DoesNotExist, ValueError):
                                pass

                        # Si pas trouvé par ID, chercher par nom et prénom
                        if not client and nom:
                            filters = {'nom__iexact': nom}
                            if prenom:
                                filters['prenom__iexact'] = prenom
                            if company:
                                filters['company'] = company

                            try:
                                # Chercher le client
                                clients = Client.objects.filter(**filters)

                                # Si téléphone fourni, filtrer davantage
                                if telephone and clients.count() > 1:
                                    clients = clients.filter(telephone=telephone)

                                if clients.count() == 1:
                                    client = clients.first()
                                elif clients.count() > 1:
                                    errors.append({'row': idx + 2, 'message': f'Plusieurs clients trouvés pour "{nom} {prenom}". Utilisez client_id ou ajoutez le téléphone.'})
                                    skipped += 1
                                    continue
                                else:
                                    errors.append({'row': idx + 2, 'message': f'Client "{nom} {prenom}" introuvable'})
                                    skipped += 1
                                    continue
                            except Exception as e:
                                errors.append({'row': idx + 2, 'message': f'Erreur lors de la recherche du client: {str(e)}'})
                                skipped += 1
                                continue

                        if not client:
                            errors.append({'row': idx + 2, 'message': f'Client "{client_id or nom}" introuvable'})
                            skipped += 1
                            continue

                        # Mettre à jour le solde du client
                        # Le solde est ajouté au solde actuel
                        if hasattr(client, 'solde'):
                            client.solde = (client.solde or Decimal('0')) + solde
                        else:
                            # Si le champ solde n'existe pas, on peut l'ajouter via un attribut personnalisé
                            # Pour l'instant, on le stocke juste
                            client.solde = solde

                        client.save()
                        updated += 1

                except Exception as e:
                    errors.append({'row': idx + 2, 'message': str(e)})
                    skipped += 1

        return {
            'stats': {
                'created': created,
                'updated': updated,
                'skipped': skipped,
                'total': len(df)
            },
            'errors': errors
        }


class ImportTemplateView(APIView):
    """
    Télécharger un template d'import
    """
    permission_classes = []  # Pas de permissions requises
    authentication_classes = []  # Pas d'authentification requise

    def get(self, request):
        try:
            import_type = request.GET.get('type', 'products')
            format_type = request.GET.get('format', 'excel')

            if import_type == 'products':
                columns = ['reference', 'code_barre', 'designation', 'description', 'prixU',
                          'categorie', 'fournisseur', 'quantite', 'stock_min', 'stock_max', 'unite_mesure']
                filename = 'template_produits'

                # Données d'exemple
                example_data = [{
                    'reference': 'PROD-001',
                    'code_barre': '1234567890123',
                    'designation': 'Exemple Produit 1',
                    'description': 'Description du produit',
                    'prixU': '99.99',
                    'categorie': 'Électronique',
                    'fournisseur': 'Fournisseur A',
                    'quantite': '100',
                    'stock_min': '10',
                    'stock_max': '500',
                    'unite_mesure': 'unité'
                }]

            elif import_type == 'categories':
                columns = ['nom', 'parent', 'description', 'couleur', 'icone']
                filename = 'template_categories'

                # Données d'exemple
                example_data = [{
                    'nom': 'Électronique',
                    'parent': '',
                    'description': 'Produits électroniques',
                    'couleur': '#3B82F6',
                    'icone': 'fas fa-laptop'
                }]

            elif import_type == 'fournisseurs':
                columns = ['libelle', 'telephone', 'email', 'adresse', 'nif', 'nis', 'ai', 'rc']
                filename = 'template_fournisseurs'

                # Données d'exemple
                example_data = [{
                    'libelle': 'Fournisseur Exemple',
                    'telephone': '0555123456',
                    'email': 'contact@fournisseur.com',
                    'adresse': '123 Rue Principale, Alger',
                    'nif': '123456789012345',
                    'nis': '123456789012345',
                    'ai': '12345678901',
                    'rc': '12/00-1234567B89'
                }]

            elif import_type == 'clients':
                columns = ['nom', 'prenom', 'telephone', 'email', 'adresse', 'lat', 'lng',
                          'secteur', 'nif', 'nis', 'ai', 'rc']
                filename = 'template_clients'

                # Données d'exemple
                example_data = [{
                    'nom': 'Superette Centrale',
                    'prenom': '',
                    'telephone': '0555987654',
                    'email': 'contact@superette.com',
                    'adresse': '45 Avenue des Palmiers, Oran',
                    'lat': '35.6976',
                    'lng': '-0.6337',
                    'secteur': 'Centre',
                    'nif': '123456789012345',
                    'nis': '123456789012345',
                    'ai': '12345678901',
                    'rc': '12/00-1234567B89'
                }]

            elif import_type == 'solde_client':
                columns = ['client_id', 'nom', 'prenom', 'telephone', 'solde', 'notes']
                filename = 'template_solde_client'

                # Données d'exemple
                example_data = [{
                    'client_id': '1',
                    'nom': 'Superette Centrale',
                    'prenom': '',
                    'telephone': '0555987654',
                    'solde': '5000.00',
                    'notes': 'Paiement initial'
                }, {
                    'client_id': '',
                    'nom': 'Benali',
                    'prenom': 'Ahmed',
                    'telephone': '0661234567',
                    'solde': '-1200.50',
                    'notes': 'Dette en cours'
                }]

            else:
                return JsonResponse({'error': 'Type non supporté'}, status=400)

            # Créer le DataFrame
            df = pd.DataFrame(example_data, columns=columns)

            if format_type == 'excel':
                # Générer un fichier Excel
                output = io.BytesIO()

                # Essayer plusieurs moteurs Excel dans l'ordre de préférence
                excel_engines = ['openpyxl', 'xlsxwriter']
                engine_used = None

                for engine in excel_engines:
                    try:
                        with pd.ExcelWriter(output, engine=engine) as writer:
                            df.to_excel(writer, index=False, sheet_name='Données')
                        engine_used = engine
                        break
                    except ImportError:
                        continue
                    except Exception as e:
                        if engine == excel_engines[-1]:  # Last engine
                            raise e
                        continue

                if engine_used is None:
                    # Si aucun moteur n'est disponible, retourner un CSV à la place
                    return self._generate_csv_response(df, filename)

                output.seek(0)

                response = HttpResponse(
                    output.read(),
                    content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
                )
                response['Content-Disposition'] = f'attachment; filename="{filename}.xlsx"'

            else:  # CSV
                response = self._generate_csv_response(df, filename)

            return response

        except Exception as e:
            # En cas d'erreur, retourner un message JSON
            return JsonResponse({
                'error': 'Erreur lors de la génération du template',
                'details': str(e)
            }, status=500)

    def _generate_csv_response(self, df, filename):
        """Génère une réponse HTTP avec un fichier CSV"""
        output = io.StringIO()
        df.to_csv(output, index=False, encoding='utf-8-sig')  # utf-8-sig pour Excel Windows
        output.seek(0)

        response = HttpResponse(output.getvalue(), content_type='text/csv; charset=utf-8-sig')
        response['Content-Disposition'] = f'attachment; filename="{filename}.csv"'
        return response


@method_decorator(csrf_exempt, name='dispatch')
class ExportProductsView(APIView):
    """
    Exporter la liste complète des produits en Excel
    """
    authentication_classes = [CsrfExemptSessionAuthentication, BasicAuthentication]
    permission_classes = [IsAuthenticated]

    def get(self, request):
        try:
            # Produits de l'entreprise de l'utilisateur (avant : toutes les entreprises)
            produits = filtrer(Produit.objects.all(), request).select_related('categorie', 'fournisseur')

            # Préparer les données
            data = []
            for produit in produits:
                data.append({
                    'reference': produit.reference,
                    'code_barre': produit.code_barre or '',
                    'designation': produit.designation,
                    'description': produit.description or '',
                    'prixU': str(produit.prixU),
                    'categorie': produit.categorie.nom if produit.categorie else '',
                    'fournisseur': produit.fournisseur.libelle if produit.fournisseur else '',
                    'quantite': produit.quantite or 0,
                    'seuil_alerte': produit.seuil_alerte or 10,
                    'seuil_critique': produit.seuil_critique or 5,
                    'unite_mesure': produit.unite_mesure or 'piece'
                })

            # Créer le DataFrame
            columns = ['reference', 'code_barre', 'designation', 'description', 'prixU',
                      'categorie', 'fournisseur', 'quantite', 'seuil_alerte', 'seuil_critique', 'unite_mesure']
            df = pd.DataFrame(data, columns=columns)

            # Générer le fichier Excel
            output = io.BytesIO()
            try:
                with pd.ExcelWriter(output, engine='openpyxl') as writer:
                    df.to_excel(writer, index=False, sheet_name='Produits')
                output.seek(0)

                response = HttpResponse(
                    output.read(),
                    content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
                )
                response['Content-Disposition'] = 'attachment; filename="liste_produits.xlsx"'
                return response
            except:
                # Fallback to CSV if Excel fails
                output = io.StringIO()
                df.to_csv(output, index=False, encoding='utf-8-sig')
                output.seek(0)

                response = HttpResponse(output.getvalue(), content_type='text/csv; charset=utf-8-sig')
                response['Content-Disposition'] = 'attachment; filename="liste_produits.csv"'
                return response

        except Exception as e:
            return JsonResponse({
                'error': 'Erreur lors de l\'export des produits',
                'details': str(e)
            }, status=500)
