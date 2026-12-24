UFS_VALIDAS = [
    "AC", "AL", "AP", "AM", "BA", "CE", "DF", "ES", "GO", "MA",
    "MT", "MS", "MG", "PA", "PB", "PR", "PE", "PI", "RJ", "RN",
    "RS", "RO", "RR", "SC", "SP", "SE", "TO"
]

# Iguais aos max_length de Pedido: o PostgreSQL rejeita textos maiores.
TAMANHOS_MAXIMOS = {"rua": 200, "bairro": 100, "cidade": 100, "complemento": 200, "nome": 200, "nome_completo": 200}


def validar_endereco(endereco):
    """
    Valida um endereço antes de salvar.
    Retorna (é_válido, lista_de_erros)
    """
    erros = []
    endereco = {campo: valor or "" for campo, valor in endereco.items()}

    for campo, maximo in TAMANHOS_MAXIMOS.items():
        if len(endereco.get(campo, "")) > maximo:
            erros.append(f"{campo.replace('_', ' ').capitalize()} muito longo")
    
    # CEP
    cep = endereco.get("cep", "").replace("-", "").strip()
    if not cep:
        erros.append("CEP é obrigatório")
    elif len(cep) != 8 or not cep.isdigit():
        erros.append("CEP deve ter 8 dígitos")
    
    # Rua
    rua = endereco.get("rua", "").strip()
    if not rua:
        erros.append("Rua é obrigatória")
    elif len(rua) < 3:
        erros.append("Rua deve ter pelo menos 3 caracteres")
    
    # Número
    numero = endereco.get("numero", "").strip()
    if not numero:
        erros.append("Número é obrigatório")
    elif len(numero) > 20:
        erros.append("Número muito longo")
    
    # Bairro
    bairro = endereco.get("bairro", "").strip()
    if not bairro:
        erros.append("Bairro é obrigatório")
    elif len(bairro) < 2:
        erros.append("Bairro inválido")
    
    # Cidade
    cidade = endereco.get("cidade", "").strip()
    if not cidade:
        erros.append("Cidade é obrigatória")
    elif len(cidade) < 2:
        erros.append("Cidade inválida")
    
    # Estado (UF)
    estado = endereco.get("estado", "").strip().upper()
    if not estado:
        erros.append("Estado é obrigatório")
    elif estado not in UFS_VALIDAS:
        erros.append("Estado inválido")
    
    return len(erros) == 0, erros
