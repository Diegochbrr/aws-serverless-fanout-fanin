# Pillow Lambda Layer (Linux x86_64 - Python 3.13)

El subdirectorio `python/` contiene las ruedas precompiladas (`manylinux2014_x86_64`) de `Pillow` para el runtime Amazon Linux 2023 de AWS Lambda y se genera automáticamente sin Docker ejecutando:

```powershell
py -3.13 scripts/build_layer.py
```
