"""Code-barres produit facultatif : vide = NULL.

Avant, un code-barres vide était enregistré '' ; deux produits sans code-barres de la même
entreprise violaient l'unicité (company, code_barre) (import de produits). On autorise NULL
et on convertit les '' existants en NULL (aucune donnée supprimée).
"""
from django.db import migrations, models


def vide_vers_null(apps, schema_editor):
    Produit = apps.get_model('API', 'Produit')
    Produit.objects.filter(code_barre='').update(code_barre=None)


def null_vers_vide(apps, schema_editor):
    # Retour arrière : NULL -> '' (attention, plusieurs produits sans code-barres d'une même
    # entreprise empêcheraient alors l'ancienne contrainte).
    Produit = apps.get_model('API', 'Produit')
    Produit.objects.filter(code_barre__isnull=True).update(code_barre='')


class Migration(migrations.Migration):

    dependencies = [
        ('API', '0099_historique_quantites_commande'),
    ]

    operations = [
        migrations.AlterField(
            model_name='produit',
            name='code_barre',
            field=models.CharField(blank=True, max_length=64, null=True, verbose_name='Code-barres'),
        ),
        migrations.RunPython(vide_vers_null, null_vers_vide),
    ]
