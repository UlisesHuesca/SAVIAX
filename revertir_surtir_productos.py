"""Reversión conjunta de 70 apartados y 38 productos SAVIAX. Simulación por defecto."""
import argparse
import hashlib
import json
import os
from pathlib import Path
from datetime import datetime, timezone

def verificar(ok, mensaje):
    if not ok:
        raise SystemExit(mensaje)

def normalizar(valor):
    return json.loads(json.dumps(valor,default=str))

def revertir(carpeta, aplicar=False, responsable=''):
    from django.db import transaction
    from dashboard.models import ArticulosparaSurtir as A
    d=Path(carpeta)/'baja_operativa'
    plan=d/'simulacion.json'
    recibo=d/'confirmado.json'
    salida=d/'reversion.json'
    verificar(plan.is_file() and recibo.is_file(),
              f'Faltan simulacion.json o confirmado.json en {d}. No se ha comprobado la aplicación original.')
    c=json.loads(recibo.read_bytes())
    raw=plan.read_bytes()
    verificar(hashlib.sha256(raw).hexdigest()==c['sha256_simulacion'],'La huella del corte inicial cambió.')
    token=c['operacion']
    verificar(c['motivo'].startswith('Baja operativa por depuración SAVIAX | '+token+' | '),'Origen desconocido.')
    if salida.exists():
        print('Existe una constancia de reversión. No se repite la operación.',salida)
        return
    lista=json.loads(raw)['filas']
    filas={r['apartado_id']:r for r in lista}
    hist={h['id']:h for h in c['historial']}
    ids=set(filas)
    verificar(len(lista)==len(ids)==len(hist)==len(c['historial'])==c['modificados']==70 and
              ids==set(hist) and set(map(str,ids))==set(c['despues']),'Las listas de IDs no coinciden.')
    for pk,r in filas.items():
        verificar(r['antes']['id']==pk and r['antes']['surtir'] is True and
                  dict(r['antes'],surtir=False)==c['despues'][str(pk)],f'Comprobante inconsistente para {pk}')
    from dashboard.models import Product, Inventario
    from django.db.models import Q
    from django.utils.dateparse import parse_datetime
    inicio=parse_datetime(c['inicio_utc'])
    salida=d/'reversion_conjunta.json'
    if salida.exists():
        print('La reversión conjunta ya tiene constancia. No se repite la operación.')
        return
    pids={r['producto_id'] for r in lista}
    verificar(len(pids)==38 and inicio is not None,'No coinciden los 38 productos o la fecha.')
    print('Operación de origen:',token)
    if aplicar:
        verificar(responsable.strip(),'Indica --responsable al aplicar.')
    motivo=f'Reversión conjunta de surtimiento y productos SAVIAX | {token} | {responsable}'
    def bloquear(q):
        return q.select_for_update() if aplicar else q
    def visibles(activo):
        base=Inventario.objects.filter(producto_id__in=pids,complete=True,producto__baja_item=not activo)
        inv=base.filter(producto__servicio=False,producto__gasto=False)
        sel=base.filter(Q(producto__familia__nombre='PRODUCTO TERMINADO',cantidad__gt=0) |
                        ~Q(producto__familia__nombre='PRODUCTO TERMINADO')).exclude(
                        producto__rev_calidad=False,producto__critico__id__in=[1,2])
        return set(inv.values_list('producto_id',flat=True)),set(sel.values_list('producto_id',flat=True))
    with transaction.atomic():
        productos={p.pk:p for p in bloquear(Product.objects.filter(pk__in=pids).order_by('pk'))}
        verificar(set(productos)==pids,'Faltan productos en esta base.')
        inventarios=list(bloquear(Inventario.objects.filter(producto_id__in=pids).order_by('pk')))
        qs=A.objects.filter(pk__in=ids).select_related('articulos__producto').order_by('pk')
        apartados={a.pk:a for a in bloquear(qs)}
        errores=[]
        for pk,p in productos.items():
            if not p.baja_item or Product.history.filter(id=pk,history_date__gte=inicio,history_type__in=['+','-']).exists():
                errores.append(f'Producto {p.codigo}: activado o recreado.')
            elif Product.history.filter(id=pk,history_date__gte=inicio).exists():
                errores.append(f'Producto {p.codigo}: tiene cambios posteriores.')
        for pk,r in filas.items():
            a=apartados.get(pk)
            h=A.history.filter(id=pk).order_by('-history_id').first()
            if not h or h.history_id!=hist[pk]['history_id'] or h.history_change_reason!=c['motivo'] or h.surtir is not False:
                errores.append(f'Apartado {pk}: historial diferente o posterior.')
                continue
            if not a or normalizar({f.attname:getattr(a,f.attname) for f in A._meta.concrete_fields})!=c['despues'][str(pk)]:
                errores.append(f'Apartado {pk}: modificado o ausente.')
                continue
            inv=a.articulos.producto
            if not inv or (a.articulos.orden_id,inv.pk,inv.producto_id,inv.ubicacion,inv.distrito_id)!=(
                r['orden_id'],r['inventario_id'],r['producto_id'],r['ubicacion'],r['distrito_id']) or productos[r['producto_id']].codigo!=r['codigo']:
                errores.append(f'Apartado {pk}: cambió la relación con la orden o el inventario.')
        if errores:
            print(*errores,sep='\n')
            raise SystemExit('Se cancela todo el lote. Sin cambios.')
        def codigos(grupo):
            return ', '.join(str(productos[i].codigo) for i in sorted(grupo))
        inv_ids,sel_ids=visibles(False)
        print('Apartados a restaurar:',len(apartados),'| Productos a reactivar:',len(productos))
        print('Inventario previsto:',len(inv_ids),'| Selector previsto:',len(sel_ids))
        print('Códigos:',codigos(pids))
        if pids-sel_ids: print('Excluidos del selector por reglas adicionales:',codigos(pids-sel_ids))
        verificar(inv_ids==pids,'Hay códigos que no aparecerían en inventario: '+codigos(pids-inv_ids))
        print('Filas de inventario vinculadas en todos los almacenes:',len(inventarios))
        if not aplicar:
            print('Simulación. No se guardó ningún cambio.')
            return
        for p in productos.values():
            p.baja_item=False
            p._change_reason=motivo
            p.save(update_fields=['baja_item'])
        for a in apartados.values():
            a.surtir=True
            a._change_reason=motivo
            a.save(update_fields=['surtir'])
        post=normalizar({r['id']:r for r in A.objects.filter(pk__in=ids).values()})
        verificar(post=={str(pk):r['antes'] for pk,r in filas.items()},'Falló la restauración de apartados. Se revierte todo.')
        def eventos(modelo,claves,**campo):
            hs=list(modelo.history.filter(id__in=claves,history_change_reason=motivo,**campo).values('id','history_id','history_date'))
            verificar(len(hs)==len(claves) and {e['id'] for e in hs}==claves,'Historial incompleto. Se revierte todo.')
            return hs
        hp=eventos(Product,pids,baja_item=False)
        ha=eventos(A,ids,surtir=True)
        reales,selector=visibles(True)
        verificar(reales==pids and selector==sel_ids,'Visibilidad distinta de la prevista. Se revierte todo.')
        tmp=d/('reversion_conjunta_'+os.urandom(8).hex()+'.tmp')
        with tmp.open('x',encoding='utf8') as f:
            json.dump(dict(origen=token,motivo=motivo,fecha_utc=datetime.now(timezone.utc),
                           productos=[dict(id=p.pk,codigo=p.codigo,baja_item_antes=True,baja_item_despues=False,
                           inventario=p.pk in reales,selector=p.pk in selector) for p in productos.values()],
                           eventos_productos=hp,eventos_apartados=ha,apartados_restaurados=post),f,default=str,ensure_ascii=False,indent=2)
            f.flush()
            os.fsync(f.fileno())
    print('Transacción confirmada: 70 apartados restaurados, 38 productos visibles en la consulta de inventario.',flush=True)
    tmp.rename(salida)
    print('Constancia:',salida)

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('carpeta',type=Path)
    p.add_argument('--aplicar',action='store_true')
    p.add_argument('--responsable',default='')
    args=p.parse_args()
    os.umask(0o077)
    os.environ.setdefault('DJANGO_SETTINGS_MODULE','inventoryproject.settings')
    import django
    django.setup()
    revertir(args.carpeta,args.aplicar,args.responsable)
