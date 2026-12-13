# Catálogo de módulos para Mochy

Hecho para Mochy Music (github.com/realidkroo/mochy-music) y sus forks.

El catálogo es un índice público y gratuito. Lee un solo archivo JSON desde tu aplicación. En Dezzy, abre la tienda de módulos y agrega esta dirección en **Fuentes del catálogo**.

```text
https://raw.githubusercontent.com/dezzy-music/mochy-module-catalog/main/catalog.json
```

Para usar tu propia lista, haz un fork del repositorio del catálogo y edita `sources.json`. La dirección se construye como `https://raw.githubusercontent.com/<dueño>/<repo>/<rama>/catalog.json`. Ejecuta el workflow **Update module catalog** o corre `python3 scripts/build_catalog.py` en tu copia local. El workflow usa el token automático de GitHub. Para que pueda proponer fuentes mediante un pull request, habilita en **Settings → Actions → General** la opción para que GitHub Actions cree pull requests.

Para proponer tu módulo, agrega el tema `mochy-module` a tu repositorio y publica una release con el `.mochypck` o un ZIP que contenga `manifest.json`. También puedes abrir un pull request con tu repositorio y, si corresponde, tus módulos en `sources.json`. Una propuesta requiere aprobación antes de entrar en el catálogo.

La lista y sus scripts se distribuyen bajo MIT. Cada módulo conserva su autor y su propia licencia.

Notas: si un repositorio guarda varios módulos en carpetas (cada uno con su `manifest.json`), el catálogo crea una entrada por módulo (campo `path`). Un módulo sin release instalable, o que necesita un servidor propio o un `module.apk` sin compilar, aparece como `available: false` y la app muestra "No disponible por ahora". Los módulos oficiales de Mochy (Monochrome, JioSaavn, Apple Music, Spotify, Navidrome) ya vienen dentro de la app y no se publican por separado, por eso no están en `sources.json`.
