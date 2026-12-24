from django import forms
from .models import Avaliacao


class AvaliacaoForm(forms.ModelForm):
    class Meta:
        model = Avaliacao
        fields = ["nome", "comentario", "estrelas", "foto"]

        widgets = {
            "nome": forms.TextInput(attrs={
                "class": "form-control",
                "placeholder": "Seu nome"
            }),
            "comentario": forms.Textarea(attrs={
                "class": "form-control",
                "placeholder": "Conte como foi sua experiência...",
                "rows": 4
            }),
            # estrelas é renderizado manualmente no template como estrelas clicáveis
            "estrelas": forms.HiddenInput(),
        }

    MAX_FOTO = 5 * 1024 * 1024

    def clean_estrelas(self):
        estrelas = self.cleaned_data["estrelas"]
        if not 1 <= estrelas <= 5:
            raise forms.ValidationError("A nota deve ser de 1 a 5.")
        return estrelas

    def clean_comentario(self):
        comentario = self.cleaned_data["comentario"]
        if len(comentario) > 1000:
            raise forms.ValidationError("O comentário deve ter até 1000 caracteres.")
        return comentario

    def clean_foto(self):
        foto = self.cleaned_data.get("foto")
        if foto and foto.size > self.MAX_FOTO:
            raise forms.ValidationError("A foto deve ter até 5 MB.")
        return foto
