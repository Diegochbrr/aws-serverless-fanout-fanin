"""Excepciones de dominio para distinguir errores permanentes vs transitorios."""


class InvalidImageError(Exception):
    """La imagen esta corrupta, vacia o tiene un formato no soportado (Fail-Fast)."""


class ImageNotFoundError(Exception):
    """El objeto solicitado no existe en el bucket de Amazon S3."""


class IncompleteFanInError(Exception):
    """Faltan resultados de una o mas ramas paralelas durante la consolidacion Fan-In."""
