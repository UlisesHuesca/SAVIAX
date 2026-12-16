"""SAVIAX. Ejecutar junto a manage.py y constancia_saviax.py.
Simula por defecto. Usa una carpeta por lote. Nunca cambia existencias."""
import argparse, csv, json, os, sys, uuid
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from collections import Counter, defaultdict
import constancia_saviax as cs

def agrupar(corte):
    grupos=defaultdict(dict)
    for k,r in corte["filas"].items():
        grupos[r["producto_id"]][k]=r
    return grupos

def ejecutar(args):
    from django.db import transaction
    from dashboard.models import Product, Inventario
    d=args.carpeta.resolve()
    if not d.exists():
        d.mkdir(mode=0o700)
        inicial=cs.captura()
        (d/'antes.json').write_text(json.dumps(inicial,ensure_ascii=False),encoding='utf8')
        (d/'antes.sha256').write_text(cs.huella(d/'antes.json'),encoding='ascii')
    if (d/'despues.json').exists() or (d/'aplicado.json').exists():
        raise SystemExit('Lote cerrado. Consulta los archivos de la carpeta.')
    if not (d/'antes.json').is_file() or not (d/'antes.sha256').is_file():
        raise SystemExit('Utiliza una carpeta nueva o un corte inicial de constancia_saviax.')
    huella=cs.huella(d/'antes.json')
    if huella!=(d/'antes.sha256').read_text().strip():
        raise SystemExit('El corte inicial no coincide con su huella.')
    a=json.loads((d/'antes.json').read_text(encoding='utf8'))
    orig=agrupar(a)
    ids=sorted(p for p,g in orig.items() if any(r['objetivo'] and not r['producto__baja_item'] for r in g.values()))
    if not ids: raise SystemExit('Sin productos activos en el alcance.')
    lote=uuid.uuid4().hex
    fecha=datetime.now(timezone.utc).isoformat()
    razon=f'SAVIAX | Depuración ubicaciones Planta Veracruz | {lote} | {args.responsable}'
    print('APLICACIÓN' if args.aplicar else 'SIMULACIÓN', lote, fecha,flush=True)
    plan=d/('plan_'+lote+'.csv')
    cambios=[]
    total=Decimal(0)
    resumen=Counter()
    with transaction.atomic():
        qs=Product.objects.filter(pk__in=ids).order_by('pk')
        if args.aplicar: qs=qs.select_for_update()
        productos={p.pk:p for p in qs}
        if args.aplicar:
            list(Inventario.objects.select_for_update().filter(producto_id__in=ids).order_by('pk').values_list('pk',flat=True))
        actual=cs.captura()
        if a['base']!=actual['base']: raise SystemExit('El corte corresponde a otra conexión.')
        grupos=agrupar(actual)
        with plan.open('x',encoding='utf-8-sig',newline='') as f:
            w=csv.writer(f)
            w.writerow(['Producto ID','Código','Inventario ID','Ubicación inicial','Cantidad inicial','Apartado inicial','Precio inicial','Valor inicial','Decisión previa'])
            for pk in ids:
                g=grupos[pk]
                p=productos.get(pk)
                if not p or not g: estado='Sin registro actual'
                elif p.baja_item: estado='Ya de baja'
                elif any(not r['objetivo'] for r in g.values()): estado='Otra ubicación o fuera de alcance'
                elif orig[pk]!=g: estado='Cambio desde el corte'
                elif not args.incluir_saldos and any(Decimal(r['cantidad']) or Decimal(r['pendiente']) for r in g.values()):
                    estado='Con existencia o apartado'
                else:
                    estado='Candidato'
                    cambios.append(p)
                    total+=cs.suma(g.values())
                resumen[estado]+=1
                for k,r in orig[pk].items():
                    codigo=r['producto__codigo'] or ''
                    if codigo.lstrip().startswith(('=','+','-','@')):codigo="'"+codigo
                    lugar=r['ubicacion'] or '(sin ubicación)'
                    if lugar.lstrip().startswith(('=','+','-','@')):lugar="'"+lugar
                    w.writerow([pk,codigo,k,lugar,r['cantidad'],r['pendiente'],r['price'],r['importe'],estado])
        print(dict(resumen),f'Valor visible de candidatos: ${total:,.2f}',plan,sep='\n',flush=True)
        if not args.aplicar:
            print('Sin bajas aplicadas.')
            return
        if not cambios: print('Sin cambios.');return
        for p in cambios:
            p._change_reason=razon
            p.baja_item=True
            p.save(update_fields=['baja_item'])
        claves=[p.pk for p in cambios]
        guardados=Product.objects.filter(pk__in=claves,baja_item=True).count()
        historico=set(Product.history.filter(id__in=claves,history_change_reason=razon,baja_item=True).values_list('id',flat=True))
        if guardados!=len(claves) or historico!=set(claves):
            raise RuntimeError('Verificación de bajas o historial fallida. Se revierte la transacción.')
    print('TRANSACCIÓN CONFIRMADA. Bajas:',len(claves),'Lote:',lote,flush=True)
    recibo=dict(lote=lote,motivo=razon,inicio=fecha,confirmacion=datetime.now(timezone.utc).isoformat(),
                productos=claves,valor_previo=str(total),resumen=dict(resumen),incluir_saldos=args.incluir_saldos,
                corte_sha256=huella,plan=plan.name)
    with (d/'aplicado.json').open('x',encoding='utf8') as f: json.dump(recibo,f,ensure_ascii=False,indent=2)
    b=cs.captura()
    with (d/'despues.json').open('x',encoding='utf8') as f: json.dump(b,f,ensure_ascii=False)
    cs.comparar(a,b,d,args.responsable)
    archivos=['antes.json','despues.json','detalle.csv','constancia.html','aplicado.json',plan.name]
    (d/'SHA256SUMS.txt').write_text(''.join(cs.huella(d/n)+'  '+n+'\n' for n in archivos),encoding='ascii')
    print('Constancia:',d/'constancia.html')

if __name__=='__main__':
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument('carpeta',type=Path)
    cli.add_argument('--responsable',required=True)
    cli.add_argument('--incluir-saldos',action='store_true',help='Incluir productos con cantidades o apartados, sin ajustar sus saldos')
    cli.add_argument('--aplicar',action='store_true',help='Guardar las bajas globales en Product')
    args=cli.parse_args()
    os.umask(0o077)
    os.environ.setdefault('DJANGO_SETTINGS_MODULE','inventoryproject.settings')
    import django
    django.setup()
    ejecutar(args)
