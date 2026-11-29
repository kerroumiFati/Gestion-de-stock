from django import forms
from django.contrib.auth.models import User, Group

class UserAdminForm(forms.ModelForm):
    # Champ hors modèle : jamais recopié tel quel dans user.password (sinon le hash
    # serait écrasé par une chaîne vide en modification). La vue appelle set_password()
    # uniquement si un nouveau mot de passe est saisi.
    password = forms.CharField(widget=forms.PasswordInput, required=False, label='Mot de passe')
    groups = forms.ModelMultipleChoiceField(queryset=Group.objects.all(), required=False, widget=forms.SelectMultiple(attrs={'class': 'form-control'}))

    class Meta:
        model = User
        fields = ['username', 'email', 'first_name', 'last_name', 'is_active', 'is_staff', 'groups']
        widgets = {
            'username': forms.TextInput(attrs={'class': 'form-control'}),
            'email': forms.EmailInput(attrs={'class': 'form-control'}),
            'first_name': forms.TextInput(attrs={'class': 'form-control'}),
            'last_name': forms.TextInput(attrs={'class': 'form-control'}),
            'is_active': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'is_staff': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        }

class GroupAdminForm(forms.ModelForm):
    class Meta:
        model = Group
        fields = ['name']
        widgets = {
            'name': forms.TextInput(attrs={'class': 'form-control'})
        }
