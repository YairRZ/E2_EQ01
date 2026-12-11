# ADR-004. App para ver los resultados de Athena

**Contexto:** el proyecto final debe seguir el flujo input → Glue → Athena → app. El input (S3 `raw/` vía API y URL prefirmada), Glue (job `cn-eq01-curar`) y Athena (workgroup `cn-eq01`) ya existían, pero ninguna app leía Athena. Además, las decisiones del motor de reglas (`raw/resultados/*.json`) no estaban en el Catálogo de Glue, así que Athena no podía responder "¿cuántas cartas se validaron?".

**Decisión:** stack nuevo `cn-eq01-app` ([`infra/fase6-app.yaml`](../infra/fase6-app.yaml)) con:

1. **Crawler de Glue** `cn-eq01-resultados` sobre `raw/resultados/`. Crea la tabla `crawler_resultados`. Usa el prefijo `crawler_` para no tocar las tablas con proyección de particiones.
2. **Lambda** `cn-eq01-app-resultados` que solo ejecuta **consultas fijas por nombre** (`decisiones`, `reglas`, `proveedores`, `expedientes` y `por_mes`). Activa el reúso de resultados de Athena por 60 minutos.
3. **API HTTP** `GET /resultados/{consulta}` con autorizador JWT de Cognito, CORS limitado al dominio de Amplify y límite de 5 solicitudes por segundo.
4. **Cliente web de Cognito** sin secreto, con SRP, más el grupo `analistas`. Solo ese grupo recibe datos; cualquier otro usuario recibe 403.
5. **App de React** (`cartas-contenido-nacional`, pestaña "Resultados AWS") publicada en **Amplify Hosting**. El despliegue en Firebase se conserva sin cambios.

| Alternativa | Costo x1 a 12 meses | Riesgo |
| --- | --- | --- |
| React en Amplify + API + Lambda (elegida) | Menos de 1 USD en Lambda, API y Athena; Amplify Hosting unos centavos al mes | Hay que mantener una Lambda y la configuración de CORS |
| Amazon QuickSight | Unos 24 USD por autor al mes | Puede no estar disponible en el plan del proyecto y sale del presupuesto |
| Streamlit local con boto3 | 0 USD de hosting | No vive en la nube y requiere credenciales de AWS en la máquina del usuario |
| La app consulta Athena directo con un identity pool | Igual que la elegida, sin Lambda | El navegador tendría permisos para enviar SQL arbitrario al workgroup |

**Actualización (11 de diciembre de 2026):** se agrega el **portal del proveedor** en la misma API. La Lambda es el mismo código que `src/api` de la Fase 3, que ahora valida que quien consulta o envía un expediente sea quien lo creó (`creado_por`). El proveedor solo recibe el estado, la decisión y los mensajes de los hallazgos; el grupo `analistas` ve todo. El bucket del lago acepta `PUT` por CORS solo desde el dominio de Amplify.

**Consecuencias:** el flujo completo queda en AWS (S3 → Glue → Athena → Lambda/API → Amplify). La app no puede enviar SQL. Los datos se actualizan con el job (07:00 UTC) y con el crawler (07:15 UTC), o a mano para una demo. Si se agrega una consulta, hay que volver a desplegar la Lambda.

**Condición de cambio:** si más de 20 personas usan el tablero o necesitan filtros libres, se evaluará QuickSight o vistas de Athena con parámetros.

**Fecha y responsable:** 10 de diciembre de 2026, Yair Rodríguez (EQ01).
