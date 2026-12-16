"""Solo lectura en Django. Ejecutar junto a manage.py antes y después de la limpieza."""
import argparse, csv, hashlib, json, os, socket, getpass
from pathlib import Path
from datetime import datetime, timezone
from decimal import Decimal as D
from html import escape

UBICACIONES = set("ALMACEN FALCON|ALM-EM|ALP|CONTENEDOR|CONTENEDOR 2|NA|S-2|T-4|TAPICERIA|ESTRUCTURAL|PATIO|".split("|"))

def captura():
    from django.db import connection
    from django.db.models import OuterRef, Subquery, Sum
    from dashboard.models import Inventario, ArticulosparaSurtir
    cfg=connection.settings_dict
    base=hashlib.sha256(str([cfg.get(k) for k in ('ENGINE','HOST','PORT','NAME')]).encode()).hexdigest()
    ap=(ArticulosparaSurtir.objects.filter(articulos__producto_id=OuterRef('pk'),surtir=True)
        .order_by().values('articulos__producto_id').annotate(s=Sum('cantidad')).values('s'))
    campos=('pk','producto_id','producto__codigo','producto__nombre','distrito__nombre','ubicacion',
            'cantidad','pendiente','price','producto__baja_item','complete','producto__servicio','producto__gasto')
    inicio=datetime.now(timezone.utc).isoformat()
    datos={}
    for r in Inventario.objects.filter(producto__isnull=False).annotate(pendiente=Subquery(ap)).values(*campos).order_by('pk'):
        visible=bool(r['complete'] and not r['producto__servicio'] and not r['producto__gasto'])
        r['objetivo']=visible and (r['distrito__nombre'] or '').casefold()=='planta veracruz' and (r['ubicacion'] or '').upper() in UBICACIONES
        r['importe']=str((r['cantidad']+(r['pendiente'] or D(0)))*r['price'] if visible and not r['producto__baja_item'] else D(0))
        for k in ('cantidad','pendiente','price'):r[k]=str(r[k] or 0)
        datos[str(r['pk'])]=r
    return dict(inicio=inicio,fin=datetime.now(timezone.utc).isoformat(),equipo=socket.gethostname(),usuario=getpass.getuser(),base=base,filas=datos)

def suma(rows):
    return sum((D(r['importe']) for r in rows),D(0))

def comparar(a,b,path,operador):
    if a['base']!=b['base'] or a['fin']>b['inicio']:raise ValueError('Base distinta o cortes fuera de orden')
    x,y=a['filas'],b['filas']
    estado={r['producto_id']:r['producto__baja_item'] for r in y.values()}
    ids={r['producto_id'] for r in x.values() if r['objetivo'] and not r['producto__baja_item']}
    bajas={p for p in ids if estado.get(p) is True}
    faltantes=ids-estado.keys()
    dentro=[r for r in x.values() if r['producto_id'] in bajas and r['objetivo']]
    fuera=[r for r in x.values() if r['producto_id'] in bajas and not r['objetivo']]
    v0,v1=suma(x.values()),suma(y.values())
    efecto=suma(dentro)+suma(fuera)
    def seguro(z):
        return "'"+z if isinstance(z,str) and z.lstrip().startswith(('=','+','-','@')) else z
    with (path/'detalle.csv').open('x',encoding='utf-8-sig',newline='') as f:
        w=csv.writer(f)
        w.writerow(['Inventario','Producto ID','Código','Descripción','Distrito inicial','Ubicación inicial','En alcance inicial','Baja antes','Baja después','Existencia antes','Apartado antes','Precio antes','Valor visible antes','Valor visible después','Ubicación final','Existencia final','Apartado final','Precio final','Mismo producto en fila final'])
        for k,r in x.items():
            p=r['producto_id']
            if p not in ids: continue
            t=y.get(k,{})
            mismo=t.get('producto_id')==p
            if not mismo:t={}
            w.writerow(map(seguro,[k,p,r['producto__codigo'],r['producto__nombre'],r['distrito__nombre'],r['ubicacion'],r['objetivo'],r['producto__baja_item'],estado.get(p,'Sin dato'),r['cantidad'],r['pendiente'],r['price'],r['importe'],t.get('importe'),t.get('ubicacion'),t.get('cantidad'),t.get('pendiente'),t.get('price'),mismo]))
    resumen=[('Productos activos en el alcance inicial',len(ids)),('Cambios de baja_item de False a True',len(bajas)),('Siguen activos',len(ids)-len(bajas)-len(faltantes)),('Sin registro final para verificar',len(faltantes)),('Inventario visible inicial',v0),('Inventario visible final',v1),('Disminución neta observada',v0-v1),('Valor inicial de las bajas dentro del alcance',suma(dentro)),('Valor inicial de las bajas en otras filas',suma(fuera)),('Diferencia restante',v0-v1-efecto)]
    cuerpo=''.join(f'<tr><td>{k}</td><td>{v if isinstance(v,int) else f"${v:,.2f}"}</td></tr>' for k,v in resumen)
    html=f"""<!doctype html><meta charset="utf-8"><title>Constancia de cambios | SAVIAX</title>
<style>body{{font:14px/1.4 Arial;color:#16344d;max-width:750px;margin:28px auto}}h3,b{{color:#006958}}table{{width:100%;border-collapse:collapse}}td{{padding:6px;border-bottom:1px solid #cadde2}}td+td{{text-align:right;font-weight:bold}}tr:nth-child(even){{background:#eef6f6}}small{{font-size:12px}}@page{{size:letter;margin:17mm}}</style>
<h3>SAVIAX &nbsp; / &nbsp; PLANTA VERACRUZ</h3><h1>Constancia de cambios en el inventario</h1>
<p>Seguimiento a la solicitud de depuración de ubicaciones virtuales de Eracilia Fernández Ramón. Responsable declarado del registro: {escape(operador)}.</p>
<p>Inicio de cada consulta en UTC<br>Antes · {escape(a['inicio'])}<br>Después · {escape(b['inicio'])}</p>
<table>{cuerpo}</table>
<h3>Alcance y método</h3>
<p>Incluye ubicaciones vacías y {escape(', '.join(sorted(UBICACIONES-{''})))}. ALMEST queda fuera de la selección inicial. Se consideran registros completos de productos activos que no son gastos ni servicios.</p>
<p>Importes en MXN. Valor visible = (cantidad + apartados por surtir) × precio. Las bajas se valoran al corte inicial, incluyendo su efecto en otras filas del mismo producto. El saldo restante puede incluir movimientos concurrentes.</p>
<p>La comparación documenta cambios observados entre cortes. No identifica por sí sola al autor de cada cambio ni demuestra una pérdida física o contable.</p>
<small>Anexos: detalle.csv, cortes JSON y huellas SHA-256. El detalle puede incluir varias filas por producto.</small>"""
    (path/'constancia.html').write_text(html,encoding='utf-8')
    print('Productos con cambio a baja:',len(bajas),'| Disminución neta:',v0-v1)

def huella(f):
    return hashlib.sha256(f.read_bytes()).hexdigest()

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('fase',choices=['antes','despues'])
    p.add_argument('carpeta',type=Path)
    p.add_argument('--responsable',default=getpass.getuser())
    args=p.parse_args()
    d=args.carpeta
    os.umask(0o077)
    os.environ.setdefault('DJANGO_SETTINGS_MODULE','inventoryproject.settings')
    import django
    django.setup()
    inicial=d/'antes.json'
    if args.fase=='antes':
        d.mkdir(mode=0o700)
        a=captura()
        inicial.write_text(json.dumps(a,ensure_ascii=False),encoding='utf8')
        (d/'antes.sha256').write_text(huella(inicial),encoding='ascii')
        print('Corte inicial guardado. Valor visible:',suma(a['filas'].values()))
    else:
        if huella(inicial)!=(d/'antes.sha256').read_text().strip():raise ValueError('El corte inicial cambió')
        a=json.loads(inicial.read_text(encoding='utf8'))
        b=captura()
        if a['base']!=b['base']:raise ValueError('Base distinta')
        with (d/'despues.json').open('x',encoding='utf8') as f:json.dump(b,f,ensure_ascii=False)
        comparar(a,b,d,args.responsable)
        archivos=['antes.json','despues.json','detalle.csv','constancia.html']
        (d/'SHA256SUMS.txt').write_text(''.join(huella(d/n)+'  '+n+'\n' for n in archivos),encoding='ascii')
    print(d.resolve())
if __name__=='__main__':main()
