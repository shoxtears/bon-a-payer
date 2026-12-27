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

{{/* The probe names a Host that the ERP, the gateway and the interface answer to. */}}
{{- define "bap.httpGet" -}}
httpGet:
  path: {{ .path }}
  port: {{ .port }}
  httpHeaders:
    - name: Host
      value: 127.0.0.1
{{- end -}}
