// Foto que não carrega (404, Cloudinary fora) vira a ilustração "sem foto".
// Fica no <head>: o erro pode ocorrer antes dos scripts do fim da página.
(function () {
    const semFoto = document.currentScript.dataset.semFoto

    document.addEventListener("error", function (e) {
        const img = e.target
        if (!(img instanceof HTMLImageElement) || img.dataset.semFoto) return

        if (img.classList.contains("img-hover")) {
            img.closest(".produto-card")?.classList.remove("tem-hover")
            img.remove()
            return
        }
        // Arte de celular fora do ar: volta para o banner padrão
        const banner = img.closest("picture.tem-celular")
        if (banner) {
            banner.classList.remove("tem-celular")
            banner.querySelector("source").remove()
            return
        }
        img.dataset.semFoto = "1"
        img.src = semFoto
    }, true)
})()
