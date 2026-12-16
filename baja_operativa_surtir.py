"""SAVIAX. Ejecutar junto a manage.py. Sin --aplicar solo genera una simulación.
Usa el aplicado.json de la depuración de ubicaciones. No registra salidas.
"""
import argparse
import hashlib
import json
import os
import uuid
from decimal import Decimal as D
from datetime import datetime, timezone
from pathlib import Path

ESPERADO = {'ubicaciones': (61,31,D('233665.58')), 'anteriores': (9,7,D('27756.82'))}

def ahora():
    return datetime.now(timezone.utc).isoformat()

def guardar(path, data):
    with path.open('x',encoding='utf-8') as f:
        json.dump(data,f,ensure_ascii=False,indent=2,default=str)
        f.flush()
        os.fsync(f.fileno())

def ejecutar(carpeta, aplicar, responsable):
    from django.db import transaction
    from dashboard.models import ArticulosparaSurtir as A
    archivo=carpeta/'aplicado.json'
    contenido=archivo.read_bytes()
    lote=json.loads(contenido)
    ids=set(lote['productos'])
    if len(ids)!=3959 or len(lote['productos'])!=3959 or not all(type(i)==int for i in ids):
        raise ValueError('Se esperaba el lote de ubicaciones de 3959 productos distintos.')
    destino=carpeta/'baja_operativa'
    destino.mkdir(mode=0o700,exist_ok=True)
    plan=destino/'simulacion.json'
    final=destino/'confirmado.json'
    if final.exists():
        print('Ya existe una constancia. No se repite la operación:',final)
        return
    if aplicar and not plan.exists():
        raise SystemExit('Primero ejecuta el comando sin --aplicar para fijar los IDs.')
    token=uuid.uuid4().hex
    motivo=f'Baja operativa por depuración SAVIAX | {token} | {responsable}'
    filtro=dict(surtir=True,articulos__producto__producto__baja_item=True)
    with transaction.atomic():
        qs=A.objects.filter(**filtro).select_related('articulos__producto__producto').order_by('pk')
        if aplicar:
            qs=qs.select_for_update()
        objetos=list(qs)
        filas=[]
        for a in objetos:
            inv=a.articulos.producto
            grupo='ubicaciones' if inv.producto_id in ids else 'anteriores'
            filas.append(dict(grupo=grupo,producto_id=inv.producto_id,codigo=inv.producto.codigo,
                inventario_id=inv.pk,ubicacion=inv.ubicacion,distrito_id=inv.distrito_id,
                precio_inventario=str(inv.price),importe=str(inv.price*a.cantidad),
                apartado_id=a.pk,orden_id=a.articulos.orden_id,
                antes={f.attname:getattr(a,f.attname) for f in A._meta.concrete_fields}))
        if not filas:
            print('Sin apartados activos de productos dados de baja. No se modificó nada.')
            return
        valido=True
        for grupo,esperado in ESPERADO.items():
            sub=[r for r in filas if r['grupo']==grupo]
            n=len(sub)
            productos=len({r['producto_id'] for r in sub})
            valor=sum((D(r['importe']) for r in sub),D(0))
            print(f'{grupo}: {n} apartados | {productos} productos | ${valor:,.4f}')
            valido &= (n,productos,valor)==esperado
        datos=dict(sha256_lote=hashlib.sha256(contenido).hexdigest(),filas=filas)
        if not valido:
            guardar(destino/f'diferencias_{token}.json',datos)
            raise SystemExit('El conjunto difiere de los resultados originales. Se cancela sin modificar registros.')
        if plan.exists():
            if json.loads(plan.read_text(encoding='utf-8'))!=json.loads(json.dumps(datos,default=str)):
                raise SystemExit('Cambiaron los registros o el lote respecto a la simulación. No se aplicaron bajas.')
        else:
            guardar(plan,datos)
        if not aplicar:
            print('Simulación de 70 apartados. Sin cambios en la BD.',plan)
            return
        inicio=ahora()
        print('Inicio de operación',token,flush=True)
        for a in objetos:
            a.surtir=False
            a._change_reason=motivo
            a.save(update_fields=['surtir'])
        pks=[r['apartado_id'] for r in filas]
        post={r['id']:r for r in A.objects.filter(pk__in=pks).values()}
        for r in filas:
            esperado=dict(r['antes'],surtir=False)
            if post.get(r['apartado_id'])!=esperado:
                raise RuntimeError('Estado final inesperado. Se revierte el lote.')
        historial=list(A.history.filter(id__in=pks,history_change_reason=motivo,surtir=False).values('id','history_id','history_date'))
        if len(historial)!=len(pks) or {h['id'] for h in historial}!=set(pks):
            raise RuntimeError('Historial incompleto. Se revierte el lote.')
        recibo=dict(operacion=token,motivo=motivo,inicio_utc=inicio,
                sha256_simulacion=hashlib.sha256(plan.read_bytes()).hexdigest(),
                modificados=len(pks),despues=post,historial=historial)
        temporal=destino/f'verificacion_{token}.json'
        guardar(temporal,recibo)
    print('Transacción confirmada. 70 apartados con surtir=False.',flush=True)
    temporal.rename(final)
    print('Constancia:',final)
    print('Apartados activos de productos dados de baja en consulta posterior:',A.objects.filter(**filtro).count())

if __name__=='__main__':
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument('carpeta',type=Path,help='Directorio que contiene aplicado.json')
    cli.add_argument('--aplicar',action='store_true')
    cli.add_argument('--responsable',required=True)
    args=cli.parse_args()
    os.umask(0o077)
    os.environ.setdefault('DJANGO_SETTINGS_MODULE','inventoryproject.settings')
    import django
    django.setup()
    ejecutar(args.carpeta,args.aplicar,args.responsable)
