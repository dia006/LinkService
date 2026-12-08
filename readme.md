## **Installazione e verifica del servizio**

Apri il Prompt dei comandi come amministratore e utilizza:

**Installazione:**

```
python link_service.py install
```

**Avvio:**

```
python link_service.py start
```

**Arresto:**

```
python link_service.py stop
```

**Rimozione:**

```
python link_service.py remove
```

**Avvio in debug:**

```
python link_service.py debug
```

Per controllare il funzionamento:

```
sc query LinkService
```

Il file di log si trova in:

```
C:\ProgramData\LinkService\link_service.log
```