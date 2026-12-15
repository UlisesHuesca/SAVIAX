"""Colocar junto a manage.py. Simular con python bajas_saviax.py
Aplicar con python bajas_saviax.py --aplicar. No modifica las vistas.
Origen: Inventario Almacenes- rev 1.xlsx, Planta Veracruz.
"""
import argparse
import os
from collections import Counter, defaultdict
from datetime import datetime, timezone

# Cada ubicación contiene exclusivamente códigos BLOQUEAR o QUITAR
# con cantidad SAVIA y conteo físico iguales a cero en el reporte.
LOTE = {
    "AL2": """
        10103 10194 10198 10210 10307 10311 10313 10314 10315 10319 10320 10321 10322 10323
        10328 10341 10342 10344 10346 10347 10348 10351 10353 10354 10356 10357 1058 1117 112
        1180 1272 144 146 147 1536 156 1612 1613 1655 1693 1694 1728 1735 1736 1740 1783 1964
        2014 215 2266 2318 2350 257 2673 2699 2865 2918 295 296 2962 3020 3021 337 3436 3447
        345 3741 3817 3818 3898 399 4010 4018 404 4295 43 4438 4439 4445 445 4783 5205 5206
        5208 545 546 547 589 6367 685 698 717 749 7490 7845 792 794 7953 7957 796 7975 7979
        799 801 810 812 8208 822 825 826 828 829 8301 8348 838 8388 843 8433 8444 8445 848
        849 855 857 863 865 867 8854 8856 912 9138 9205 9636 9691 9712 9784 9845 9928 M262
        M264 M268 M269 M271 M272 M277 M279 M280 M286 M293 M294 M301 M302 M303 M305 M306 M310
        M315 M317 M318 M320 M329 M330 M331 M334 M337 M340 M341 M344 M349 M350 M351 M388 M506
    """.split(),
    "AL3": """
        1021 10238 1024 10269 10270 1033 1036 10387 1052 10567 1067 1078 1173 1183 1329 1372
        1403 1435 1436 1446 1505 1548 1562 1580 1654 169 1721 2102 2128 2278 277 2976 3052
        3521 3525 4020 4022 4023 4026 4029 4030 4031 4032 4033 4035 4036 4037 4039 4058 4059
        4064 4065 4066 4067 4074 4078 4079 4084 4096 4348 4349 4386 4387 4716 492 608 632
        6740 8054 816 819 8394 958 960 961 963 964 967 968 975 982 985 995 M251 M256 M529
    """.split(),
    "AL4": """
        1001 1002 10031 1004 1005 1006 1011 10139 10498 10500 1200 1204 1237 1688 1764 202
        222 2370 2778 327 3309 4124 4125 4130 4138 4139 4140 4215 4216 429 444 5199 5678 6897
        7881 918 973 977 978 979 980 987 998 999 9996
    """.split(),
    "ALM-1M": """
        1563 926 M091 M092 M176 M188 M190 M194 M550 M625 M626 M641 M643 M644 M646 M702 M703
        M704 M714
    """.split(),
    "ALM-2M": """
        3665 4298 431 M314 M649 M653
    """.split(),
    "ALM-3M": """
        628 M066 M728
    """.split(),
    "ALM-4M": """
        M423 M686 M695
    """.split(),
}


def procesar(aplicar=False):
    from django.db import transaction
    from dashboard.models import Product, Inventario

    origen = {codigo: lugar for lugar, lista in LOTE.items() for codigo in lista}
    if len(origen) != 335 or sum(map(len, LOTE.values())) != 335:
        raise ValueError("El lote debe contener 335 códigos únicos.")
    resumen = Counter()
    lote = datetime.now(timezone.utc).isoformat()
    print("APLICACIÓN" if aplicar else "SIMULACIÓN", lote, flush=True)
    with transaction.atomic():
        productos = Product.objects.filter(codigo__in=list(origen)).order_by("pk")
        if aplicar:
            productos = productos.select_for_update()
        por_codigo = {p.codigo: p for p in productos}
        inventarios = Inventario.objects.filter(
            producto_id__in=[p.pk for p in por_codigo.values()]
        ).order_by("pk")
        if aplicar:
            inventarios = inventarios.select_for_update()
        filas = defaultdict(list)
        for inv in inventarios:
            filas[inv.producto_id].append(inv)
        Distrito = Inventario._meta.get_field("distrito").remote_field.model
        nombres = dict(Distrito.objects.values_list("pk", "nombre"))
        cambios = []
        for codigo, lugar in origen.items():
            p = por_codigo.get(codigo)
            detalle = ""
            if p is None:
                estado = "Código no encontrado"
            elif p.baja_item:
                estado = "Ya estaba de baja"
            else:
                registros = filas[p.pk]
                saldos = [i for i in registros if i.cantidad != 0]
                if saldos:
                    estado = "Revisar saldo"
                    detalle = ", ".join(
                        f"{nombres.get(i.distrito_id)} / {i.ubicacion} = {i.cantidad}"
                        for i in saldos
                    )
                elif not any(
                    (nombres.get(i.distrito_id) or "").strip().casefold() == "planta veracruz"
                    and (i.ubicacion or "").strip().upper() == lugar
                    for i in registros
                ):
                    estado = "Sin coincidencia de distrito y ubicación"
                else:
                    estado = "Candidato"
                    cambios.append(p)
            resumen[estado] += 1
            print(codigo, lugar, estado, detalle, sep=" | ")
        if aplicar:
            for p in cambios:
                p.baja_item = True
                p._change_reason = f"Depuración Planta Veracruz rev 1 | {origen[p.codigo]} | {lote}"
                p.save(update_fields=["baja_item"])
            if Product.objects.filter(pk__in=[p.pk for p in cambios], baja_item=True).count() != len(cambios):
                raise RuntimeError("Verificación fallida. Se revierte el lote.")
    print("Resumen de los 335 códigos:", dict(resumen))
    print("Bajas confirmadas:", len(cambios) if aplicar else 0)
    return resumen


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--aplicar", action="store_true", help="Guardar las bajas elegibles")
    args = parser.parse_args()
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "inventoryproject.settings")
    import django
    django.setup()
    procesar(args.aplicar)
