"""Reporte de solo lectura. Ejecutar junto a manage.py con la carpeta del lote."""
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

def reporte(carpeta):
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
    def bloquear(q):
        return q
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
        from decimal import Decimal as D
        from collections import defaultdict
        from dashboard.models import Order
        from django.db.models import Sum
        folios=dict(Order.objects.filter(pk__in=[r['orden_id'] for r in lista]).values_list('id','folio'))
        reservas=dict(A.objects.filter(surtir=True,articulos__producto_id__in=[i.pk for i in inventarios]).values_list('articulos__producto_id').annotate(s=Sum('cantidad')))
        detalle=[]
        por_producto=defaultdict(list)
        por_orden=defaultdict(list)
        for k,a in apartados.items():
            r=filas[k]
            inv=a.articulos.producto
            prod=productos[inv.producto_id]
            folio=folios.get(r['orden_id']) or 'Sin folio'
            unidad=str(prod.unidad or '')
            grupo='Ubicaciones' if r['grupo']=='ubicaciones' else 'Anteriores'
            fila=[folio,prod.codigo,prod.nombre,unidad,a.cantidad,inv.ubicacion or 'Sin ubicación',inv.price,
                  a.cantidad*inv.price,D(r['importe']),grupo,k,r['orden_id'],inv.pk,prod.pk]
            detalle.append(fila)
            por_producto[prod.pk].append(fila)
            por_orden[r['orden_id']].append(fila)
        def total(rr,col):
            return sum((f[col] for f in rr),D(0))
        resumen=[]
        for pid,rr in por_producto.items():
            reg=[i for i in inventarios if i.producto_id==pid and i.complete and not productos[pid].servicio and not productos[pid].gasto]
            saldo=sum((i.cantidad*i.price for i in reg),D(0))
            previos=sum(((reservas.get(i.pk) or 0)*i.price for i in reg),D(0))
            nuevo=sum((r[7] for r in rr if r[12] in {i.pk for i in reg}),D(0))
            resumen.append([*rr[0][1:4],len(rr),total(rr,4),total(rr,7),saldo,previos,saldo+previos+nuevo,'Sí' if pid in sel_ids else 'No',pid])
        solicitudes=[[rr[0][0],k,len(rr),len({r[13] for r in rr}),total(rr,7)] for k,rr in por_orden.items()]
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, LongTable, TableStyle, PageBreak
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.colors import HexColor
    from reportlab.lib.pagesizes import landscape,letter
    from xml.sax.saxutils import escape
    fecha=datetime.now(timezone.utc)
    archivo=d/fecha.strftime('Detalle_surtimiento_%Y%m%d_%H%M%S_%f.pdf')
    doc=SimpleDocTemplate(str(archivo),pagesize=landscape(letter),leftMargin=29,rightMargin=29,topMargin=52,bottomMargin=45,title='SAVIAX | Detalle previo de surtimiento')
    navy='#14334B'
    green='#006C60'
    def texto(x,size=9,bold=False,col=navy,align=0):
        return Paragraph(escape(str(x if x is not None else '—')),ParagraphStyle('s',fontName='Helvetica-Bold' if bold else 'Helvetica',fontSize=size,leading=size+2.5,textColor=HexColor(col),alignment=align))
    def fondo(c,doc):
        c.setFillColor(HexColor(green))
        c.rect(32,588,728,3,fill=1,stroke=0)
        c.setFont('Helvetica-Bold',9)
        c.drawString(33,570,'SAVIAX   /   PLANTA VERACRUZ     •     PREVIO A LA REVERSIÓN')
        c.drawRightString(759,570,fecha.strftime('%d/%m/%Y    %H:%M UTC'))
        c.setFillColor(HexColor(navy))
        c.setFont('Helvetica',8)
        c.drawString(33,24,'Operación de origen  '+token+'     |     Consulta de solo lectura     |     MXN')
        c.drawRightString(759,24,'Página '+str(doc.page))
    def dinero(x):return f'${x:,.2f}'
    def tabla(enc,rows,widths,numeros):
        data=[]
        for i,row in enumerate([enc]+rows):
            data.append([texto(v,8 if i==0 else 8.5,i==0 or j==0 or i==len(rows),'#FFFFFF' if i==0 else navy,2 if j in numeros else 0) for j,v in enumerate(row)])
        tbl=LongTable(data,colWidths=widths,repeatRows=1)
        tbl.setStyle(TableStyle([('BACKGROUND',(0,0),(-1,0),HexColor(navy)),('ROWBACKGROUNDS',(0,1),(-1,-1),[HexColor('#EDF5F5'),HexColor('#FFFFFF')]),('BACKGROUND',(0,-1),(-1,-1),HexColor('#D3EDE6')),('VALIGN',(0,0),(-1,-1),'MIDDLE'),('LEFTPADDING',(0,0),(-1,-1),4),('RIGHTPADDING',(0,0),(-1,-1),4),('TOPPADDING',(0,0),(-1,-1),5),('BOTTOMPADDING',(0,0),(-1,-1),5)]))
        return tbl
    story=[texto('Productos que volverían a estar disponibles para surtir',19,True),Spacer(1,8),
           texto(f'{len(resumen)} productos   |   {len(detalle)} apartados   |   {len(solicitudes)} solicitudes   |   Valor a precio actual: {dinero(total(detalle,7))}',12,True,green),Spacer(1,6),
           texto(f'Valor original de los apartados: {dinero(total(detalle,8))}. Aumento estimado del inventario visible con existencias y apartados: {dinero(total(resumen,8))}.',10),Spacer(1,6),
           texto('La cantidad agrupa los apartados por código. La columna Selector indica si el producto cumple los filtros base para nuevas solicitudes. La disponibilidad física se comprueba en almacén.'),Spacer(1,10)]
    lineas=[]
    for r in sorted(resumen,key=lambda r:str(r[0])):
        rr=por_producto[r[-1]]
        lugares=', '.join(sorted({str(f[5]) for f in rr}))
        lineas.append([r[0],r[1],lugares,r[2],r[3],f'{r[4]:,.2f}',dinero(r[5]),r[9]])
    lineas.append(['Total',f'{len(resumen)} productos','','',len(detalle),'',dinero(total(detalle,7)),''])
    story.extend([tabla(['Código','Producto','Ubicación','Unidad','Apartados','Cantidad','Importe actual','Selector'],lineas,[57,269,92,52,60,58,83,52],{4,5,6}),PageBreak(),texto('Apartados por solicitud',19,True),Spacer(1,7),texto('Cada fila representa un apartado. El importe actual es la cantidad pendiente multiplicada por el precio de inventario. Los importes se suman antes del redondeo.'),Spacer(1,10)])
    lineas=[]
    for f in sorted(detalle,key=lambda f:(str(f[0]),str(f[1]),f[10])):
        lineas.append([f[0] if f[0]!='Sin folio' else 'ID '+str(f[11]),f[10],f[1],f[2],f[4],f[3],dinero(f[6]),dinero(f[7]),dinero(f[8])])
    lineas.append(['Total',len(detalle),'','','','','',dinero(total(detalle,7)),dinero(total(detalle,8))])
    story.append(tabla(['Folio','ID apartado','Código','Producto','Cantidad','Unidad','Precio actual','Importe actual','Importe original'],lineas,[60,58,52,211,56,44,75,83,84],{4,6,7,8}))
    doc.build(story,onFirstPage=fondo,onLaterPages=fondo)
    print('PDF generado:',archivo.resolve())

if __name__=='__main__':
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument('carpeta',type=Path)
    args=cli.parse_args()
    os.umask(0o077)
    os.environ.setdefault('DJANGO_SETTINGS_MODULE','inventoryproject.settings')
    import django
    django.setup()
    reporte(args.carpeta)
