{{- define "bap.selector" -}}
app.kubernetes.io/name: bon-a-payer
app.kubernetes.io/instance: {{ .root.Release.Name }}
app.kubernetes.io/component: {{ .component }}
{{- end -}}

{{- define "bap.image" -}}
image: {{ printf "%s:%s" .Values.image.repository .Values.image.tag | quote }}
imagePullPolicy: Never
{{- end -}}

{{/* Of every pod. The argument is the user and group id. */}}
{{- define "bap.pod" -}}
automountServiceAccountToken: false
enableServiceLinks: false
securityContext:
  runAsNonRoot: true
  runAsUser: {{ . }}
  runAsGroup: {{ . }}
  fsGroup: {{ . }}
  seccompProfile:
    type: RuntimeDefault
{{- end -}}

{{- define "bap.container" -}}
securityContext:
  allowPrivilegeEscalation: false
  readOnlyRootFilesystem: true
  capabilities:
    drop: [ALL]
{{- end -}}

{{- define "bap.databaseEnv" -}}
- name: BAP_DATABASE_URL
  valueFrom:
    secretKeyRef:
      name: postgres
      key: url
{{- end -}}

{{/* The demo's own certificate, as in docker-compose.yml. */}}
{{- define "bap.calibrationEnv" -}}
- name: BAP_CALIBRATION
  value: fixtures/demo/calibration.json
{{- end -}}

{{- define "bap.telemetryEnv" -}}
{{- with .Values.telemetry.endpoint }}
- name: OTEL_EXPORTER_OTLP_ENDPOINT
  value: {{ . | quote }}
{{- end }}
{{- end -}}

{{/*
Start only when the named Services accept a connection, which is when their pods are ready.
Without it a process exits at its start and Kubernetes waits longer before each new try.
*/}}
{{- define "bap.waitFor" -}}
- name: wait
  {{- include "bap.image" .root | nindent 2 }}
  command:
    - python
    - -c
    - |
      import socket, sys, time
      for service in sys.argv[1:]:
          host, port = service.split(":")
          while True:
              try:
                  socket.create_connection((host, int(port)), 2).close()
                  break
              except OSError:
                  time.sleep(2)
  args: {{ toJson .services }}
  resources: {{- toYaml .root.Values.resources.migrate | nindent 4 }}
  {{- include "bap.container" . | nindent 2 }}
{{- end -}}

{{/* The probe names a Host that the ERP, the gateway and the interface answer to. */}}
{{- define "bap.httpGet" -}}
httpGet:
  path: {{ .path }}
  port: {{ .port }}
  httpHeaders:
    - name: Host
      value: 127.0.0.1
{{- end -}}
