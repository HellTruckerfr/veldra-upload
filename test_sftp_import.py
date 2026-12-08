import sys
try:
    import veldra_sftp
    print("SFTP_MODULE_OK:", True)
    print("PARAMIKO_AVAILABLE:", veldra_sftp.PARAMIKO_AVAILABLE)
    if veldra_sftp.PARAMIKO_AVAILABLE:
        import paramiko
        print("PARAMIKO_VERSION:", paramiko.__version__)
except Exception as e:
    print("SFTP_MODULE_OK:", False)
    print("ERROR:", str(e))
    import traceback
    traceback.print_exc()
