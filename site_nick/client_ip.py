from ipaddress import ip_address


def obter_ip(request):
    """
    IP real do cliente, usado no rate limiting e nos logs.

    CF-Connecting-IP é sobrescrito pela Cloudflare (que fica na frente do Render),
    então o cliente não consegue forjá-lo. X-Forwarded-For não é usado: o primeiro
    valor da lista pode ser inventado por quem faz a requisição.
    """
    for candidato in (request.META.get('HTTP_CF_CONNECTING_IP'), request.META.get('REMOTE_ADDR')):
        try:
            return str(ip_address((candidato or '').strip()))
        except ValueError:
            continue
    return '0.0.0.0'
