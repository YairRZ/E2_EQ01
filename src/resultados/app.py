"""Lambda cn-eq01-app-resultados (Fase 6).

GET /resultados/{consulta}  ->  corre en Athena una consulta FIJA y regresa sus renglones en JSON.

- La app nunca manda SQL: solo el nombre de la consulta. Así no hay inyección posible.
- Solo usuarios del grupo de Cognito "analistas" (claim cognito:groups del token).
- Reúso de resultados de Athena (60 min): la misma consulta repetida no vuelve a escanear S3.
- Lee las tablas curated/ del job de Glue y la tabla crawler_resultados que crea el crawler.
"""
import json
import os
import time

import boto3

ATHENA = boto3.client("athena")
DB = os.environ["GLUE_DB"]
WG = os.environ["WORKGROUP"]
GRUPO = os.environ.get("GRUPO_PERMITIDO", "analistas")
ESPERA_MAX_S = 24  # el API HTTP corta a los 30 s

R = f"{DB}.crawler_resultados"
E = f"{DB}.expedientes"

CONSULTAS = {
    # Cuántos expedientes terminó el motor de reglas en cada decisión.
    "decisiones": f"""
        SELECT decision, COUNT(*) AS expedientes
        FROM {R}
        GROUP BY decision
        ORDER BY expedientes DESC""",
    # Reglas que más se disparan y con qué resultado (rechazo o revisión humana).
    "reglas": f"""
        SELECT h.regla_id, h.resultado, COUNT(*) AS veces, MIN(h.mensaje) AS mensaje
        FROM {R} CROSS JOIN UNNEST(hallazgos) AS t(h)
        GROUP BY h.regla_id, h.resultado
        ORDER BY veces DESC
        LIMIT 20""",
    # Monto facturado y decisiones por proveedor (join curated/ con resultados del motor).
    "proveedores": f"""
        SELECT e.proveedor_rfc, e.proveedor_nombre,
               COUNT(*) AS expedientes,
               SUM(e.subtotal_mxn) AS subtotal_mxn,
               COUNT_IF(r.decision = 'VALIDADO') AS validados,
               COUNT_IF(r.decision = 'OBSERVACIONES') AS con_observaciones,
               COUNT_IF(r.decision = 'REVISION_HUMANA') AS revision_humana
        FROM {E} e
        LEFT JOIN {R} r ON r.expediente_id = e.expediente_id
        GROUP BY e.proveedor_rfc, e.proveedor_nombre
        ORDER BY subtotal_mxn DESC
        LIMIT 50""",
    # Últimos expedientes evaluados, con su CFDI curado.
    "expedientes": f"""
        SELECT r.expediente_id, e.proveedor_nombre, CAST(e.fecha_cfdi AS varchar) AS fecha_cfdi,
               e.moneda, e.total, r.decision, CARDINALITY(r.hallazgos) AS hallazgos,
               r.firma_estado, r.modelo_bedrock, r.evaluado_en
        FROM {R} r
        LEFT JOIN {E} e ON e.expediente_id = r.expediente_id
        ORDER BY r.evaluado_en DESC
        LIMIT 100""",
    # Monto por mes: usa las particiones anio/mes del Parquet.
    "por_mes": f"""
        SELECT anio, mes, COUNT(*) AS expedientes, SUM(subtotal_mxn) AS subtotal_mxn
        FROM {E}
        GROUP BY anio, mes
        ORDER BY anio, mes""",
}


def resp(codigo, cuerpo):
    return {"statusCode": codigo, "headers": {"Content-Type": "application/json", "Cache-Control": "no-store"},
            "body": json.dumps(cuerpo, ensure_ascii=False, default=str)}


def grupos(ev):
    claims = (((ev.get("requestContext") or {}).get("authorizer") or {}).get("jwt") or {}).get("claims") or {}
    g = claims.get("cognito:groups") or ""
    # El autorizador JWT del API HTTP entrega la lista como texto "[a b]".
    return set(g.strip("[]").replace(",", " ").split()) if isinstance(g, str) else set(g)


def correr(sql):
    qid = ATHENA.start_query_execution(
        QueryString=sql, WorkGroup=WG, QueryExecutionContext={"Database": DB},
        ResultReuseConfiguration={"ResultReuseByAgeConfiguration": {"Enabled": True, "MaxAgeInMinutes": 60}},
    )["QueryExecutionId"]
    inicio, pausa = time.time(), 0.3
    while True:
        q = ATHENA.get_query_execution(QueryExecutionId=qid)["QueryExecution"]
        estado = q["Status"]["State"]
        if estado == "SUCCEEDED":
            break
        if estado in ("FAILED", "CANCELLED"):
            raise RuntimeError(q["Status"].get("StateChangeReason", estado))
        if time.time() - inicio > ESPERA_MAX_S:
            ATHENA.stop_query_execution(QueryExecutionId=qid)
            raise TimeoutError("La consulta tardó demasiado")
        time.sleep(pausa)
        pausa = min(pausa * 1.5, 2)

    columnas, filas, token = None, [], None
    while True:
        kw = {"QueryExecutionId": qid, "MaxResults": 1000}
        if token:
            kw["NextToken"] = token
        page = ATHENA.get_query_results(**kw)
        if columnas is None:
            columnas = [c["Name"] for c in page["ResultSet"]["ResultSetMetadata"]["ColumnInfo"]]
            datos = page["ResultSet"]["Rows"][1:]  # el primer renglón son los encabezados
        else:
            datos = page["ResultSet"]["Rows"]
        filas += [[d.get("VarCharValue") for d in fila["Data"]] for fila in datos]
        token = page.get("NextToken")
        if not token:
            break
    stats = q.get("Statistics") or {}
    return {
        "columnas": columnas, "filas": filas,
        "bytes_escaneados": stats.get("DataScannedInBytes", 0),
        "reusado": bool((stats.get("ResultReuseInformation") or {}).get("ReusedPreviousResult")),
        "ms_motor": stats.get("EngineExecutionTimeInMillis"),
        "query_id": qid,
    }


def handler(ev, _ctx):
    if GRUPO not in grupos(ev):
        return resp(403, {"error": f"Tu usuario no está en el grupo '{GRUPO}'."})
    nombre = ((ev.get("pathParameters") or {}).get("consulta") or "").strip()
    if nombre == "catalogo":
        return resp(200, {"consultas": sorted(CONSULTAS)})
    sql = CONSULTAS.get(nombre)
    if not sql:
        return resp(404, {"error": "Consulta desconocida", "consultas": sorted(CONSULTAS)})
    try:
        return resp(200, {"consulta": nombre, **correr(sql)})
    except TimeoutError as e:
        return resp(504, {"error": str(e)})
    except Exception as e:  # noqa: BLE001 - se registra y se responde sin detalles internos
        print(json.dumps({"consulta": nombre, "error": str(e)}))
        return resp(502, {"error": "Athena no pudo completar la consulta. Revisa los logs de la Lambda."})
