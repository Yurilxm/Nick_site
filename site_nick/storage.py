import uuid

import cloudinary
import cloudinary.uploader
from django.core.files.storage import Storage
from django.utils.deconstruct import deconstructible


@deconstructible
class CloudinaryMediaStorage(Storage):

    def _save(self, name, content):
        # Remove extensão do public_id
        # Sufixo aleatório: sem ele, um visitante que enviasse uma foto com o mesmo
        # nome de outra substituiria a imagem já aprovada.
        public_id = f"{name.rsplit('.', 1)[0]}_{uuid.uuid4().hex[:12]}"
        result = cloudinary.uploader.upload(
            content,
            public_id=public_id,
            resource_type='auto',
            overwrite=False,
        )
        return result['secure_url']

    def url(self, name):
        return name  # já salva a URL completa

    def exists(self, name):
        return False  # deixa o Cloudinary gerenciar duplicatas

    def delete(self, name):
        pass