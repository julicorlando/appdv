# ApPdv Operação para Android

O app abre a interface móvel do ApPdv em uma WebView restrita ao servidor HTTPS configurado. A autenticação e as operações são executadas no servidor. Requer Android 8 ou superior e conexão com o ApPdv.

## Preparação do servidor

Publique esta revisão do ApPdv e aplique as migrações do Django. No Docker Compose, o entrypoint executa as migrações e coleta os arquivos estáticos. A interface móvel fica em `/mobile/`.

## Build

Abra a pasta `android` no Android Studio, com o SDK 35 e Gradle 8.9. Para gerar um APK de teste pelo terminal, rode `gradle assembleDebug` nessa pasta. A saída fica em `app/build/outputs/apk/debug/`.

## Uso

Na primeira abertura, informe o endereço HTTPS do ApPdv, entre com sua conta e selecione a empresa. O caixa aberto pelo Android fica disponível no caixa web do mesmo operador. Gerentes e administradores podem pesquisar produtos e registrar entradas na unidade base do estoque.
