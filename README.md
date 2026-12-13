# LinkService

## **Description**

LinkService is a Windows service written in Python that acts as a Directory Link Manager. It ensures that the directory structure in a designated `active` folder is correctly linked (via symbolic links or directory junctions) to one or more `linked` source locations. This is particularly useful for managing large datasets or model files across different drives while maintaining a consistent directory structure in your application's workspace.

The service monitors the `active` directory and automatically recreates or updates links to ensure they point to the correct source locations defined in `config.json`.

## **Installation and Usage**

### **Prerequisites**

*   **Python 3.x** installed on Windows.
*   **pywin32** library installed:
    ```cmd
    pip install pywin32
    ```
*   **Administrator Privileges**: Required for installing and running the service.

### **Configuration**

Before installing, configure the `config.json` file to specify your `active` directory and the source `linked` directories.

### **Service Management**

Open **Command Prompt (CMD)** or **PowerShell** as an **Administrator** and use the following commands:

**Install the service:**
```cmd
python link_service.py install
```

**Start the service:**
```cmd
python link_service.py start
```

**Stop the service:**
```cmd
python link_service.py stop
```

**Remove the service:**
```cmd
python link_service.py remove
```

**Run in debug mode (for troubleshooting):**
```cmd
python link_service.py debug
```

**Check service status:**
```cmd
sc query LinkService
```

### **Logs**

The service logs its activities to the following location:
`C:\ProgramData\LinkService\link_service.log`
