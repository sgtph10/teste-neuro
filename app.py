from flask import Flask, request, jsonify
from flask_cors import CORS
import os
import uuid
import json
import qrcode
import io
import base64
import mercadopago
import sqlite3
from datetime import datetime, timedelta, timezone
import threading
import time
from dotenv import load_dotenv
import tempfile

# Carregar variáveis de ambiente
load_dotenv()

app = Flask(__name__)
app.secret_key = os.getenv('FLASK_SECRET_KEY', 'your-secret-key-here')
CORS(app)

# Configuração do banco de dados
if os.getenv('RENDER'):
    # No Render, usar diretório temporário
    DB_PATH = os.path.join(tempfile.gettempdir(), 'neuro_test.db')
    print(f"🔧 Ambiente Render detectado - DB Path: {DB_PATH}")
else:
    DB_PATH = 'neuro_test.db'
    print(f"🔧 Ambiente local - DB Path: {DB_PATH}")

# Configurações do Mercado Pago
MP_ACCESS_TOKEN = os.getenv('MP_ACCESS_TOKEN')
if not MP_ACCESS_TOKEN:
    raise ValueError("MP_ACCESS_TOKEN não encontrado no arquivo .env")

if MP_ACCESS_TOKEN.startswith('TEST-'):
    print("⚠️  AVISO: Usando token de TESTE. Para produção, use token de PRODUÇÃO!")

sdk = mercadopago.SDK(MP_ACCESS_TOKEN)

def get_db_connection():
    """Função para obter conexão com o banco de dados"""
    try:
        conn = sqlite3.connect(DB_PATH, timeout=30.0)
        conn.execute("PRAGMA journal_mode=WAL")  # Melhor performance
        return conn
    except Exception as e:
        print(f"❌ Erro ao conectar ao banco: {e}")
        raise

def init_db():
    """Inicializar banco de dados SQLite"""
    try:
        conn = get_db_connection()
        cursor = conn.cursor()

        # Tabela para armazenar testes neurológicos
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS neuro_tests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                uuid TEXT UNIQUE NOT NULL,
                user_answers TEXT NOT NULL,
                depression_score INTEGER NOT NULL,
                adhd_score INTEGER NOT NULL,
                anxiety_score INTEGER NOT NULL,
                neurological_score INTEGER NOT NULL,
                total_score INTEGER NOT NULL,
                payment_id TEXT,
                payment_status TEXT DEFAULT 'pending',
                qr_code_data TEXT,
                customer_email TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                expires_at TIMESTAMP
            )
        ''')

        # Tabela para logs de webhook
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS neuro_webhook_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                payment_id TEXT,
                status TEXT,
                data TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        conn.commit()
        conn.close()
        print("✅ Banco de dados neurológico inicializado com sucesso")
    except Exception as e:
        print(f"❌ Erro ao inicializar banco: {e}")
        raise

# Inicializar banco
try:
    init_db()
except Exception as e:
    print(f"❌ ERRO CRÍTICO: Falha ao inicializar banco de dados: {e}")

# Limpeza automática de testes expirados
def cleanup_expired_tests():
    """Limpeza automática de testes expirados"""
    while True:
        try:
            conn = get_db_connection()
            cursor = conn.cursor()
            cursor.execute(
                'DELETE FROM neuro_tests WHERE expires_at < ? AND payment_status = "pending"',
                (datetime.now(),))
            deleted = cursor.rowcount
            if deleted > 0:
                print(f"🧹 Limpeza: {deleted} testes neurológicos expirados removidos")
            conn.commit()
            conn.close()
        except Exception as e:
            print(f"❌ Erro na limpeza: {e}")

        # Executar a cada hora
        time.sleep(3600)

# Iniciar thread de limpeza
cleanup_thread = threading.Thread(target=cleanup_expired_tests, daemon=True)
cleanup_thread.start()

@app.route('/')
def index():
    """Página inicial - servir arquivo HTML"""
    try:
        # Tentar encontrar o arquivo index.html
        possible_paths = ['index.html', './index.html', 'templates/index.html', 'neuro_test.html']
        
        for path in possible_paths:
            try:
                with open(path, 'r', encoding='utf-8') as f:
                    return f.read()
            except FileNotFoundError:
                continue
        
        # Se não encontrar o arquivo, retornar uma página simples
        return """
        <!DOCTYPE html>
        <html>
        <head><title>Teste de Saúde Neurológica</title></head>
        <body>
        <h1>Teste de Saúde Neurológica API</h1>
        <p>API está funcionando! Arquivo HTML não encontrado.</p>
        <a href="/health">Verificar saúde da API</a>
        </body>
        </html>
        """
    except Exception as e:
        print(f"❌ Erro ao carregar página inicial: {e}")
        return jsonify({"error": "Erro ao carregar página"}), 500

@app.route('/submit_neuro_test', methods=['POST'])
def submit_neuro_test():
    """Recebe as respostas do teste neurológico e calcula pontuações por categoria"""
    try:
        print("📥 Recebendo dados do teste neurológico...")
        
        # Verificar se há dados JSON
        if not request.is_json:
            print("❌ Request não é JSON")
            return jsonify({"error": "Content-Type deve ser application/json"}), 400
        
        data = request.get_json()
        if not data:
            print("❌ Dados JSON vazios")
            return jsonify({"error": "Dados JSON inválidos ou vazios"}), 400
        
        print(f"📊 Dados recebidos: {data}")
        
        user_answers = data.get('answers', [])
        customer_email = data.get('email', 'cliente@neuro-test.com.br')
        
        print(f"📝 Respostas: {len(user_answers)} itens")
        print(f"📧 Email: {customer_email}")
        
        # Validação do número de respostas
        if len(user_answers) != 20:
            error_msg = f"Número incorreto de respostas: {len(user_answers)}/20"
            print(f"❌ {error_msg}")
            return jsonify({"error": error_msg}), 400
        
        # Validação dos tipos de dados das respostas (escala 0-3)
        for i, answer in enumerate(user_answers):
            if not isinstance(answer, int) or answer < 0 or answer > 3:
                error_msg = f"Resposta inválida na posição {i}: {answer} (deve ser inteiro entre 0-3)"
                print(f"❌ {error_msg}")
                return jsonify({"error": error_msg}), 400

        # Calcular pontuações por categoria
        # Cada categoria tem 5 perguntas (0-3 pontos cada = máximo 15 por categoria)
        
        # Depressão: perguntas 0-4
        depression_score = sum(user_answers[0:5])
        
        # TDAH: perguntas 5-9
        adhd_score = sum(user_answers[5:10])
        
        # Ansiedade: perguntas 10-14
        anxiety_score = sum(user_answers[10:15])
        
        # Neurológico: perguntas 15-19
        neurological_score = sum(user_answers[15:20])
        
        # Pontuação total
        total_score = depression_score + adhd_score + anxiety_score + neurological_score

        print(f"🎯 Pontuações calculadas:")
        print(f"   Depressão: {depression_score}/15")
        print(f"   TDAH: {adhd_score}/15")
        print(f"   Ansiedade: {anxiety_score}/15")
        print(f"   Neurológico: {neurological_score}/15")
        print(f"   Total: {total_score}/60")

        # Gerar UUID único
        test_uuid = str(uuid.uuid4())
        print(f"🆔 UUID gerado: {test_uuid}")

        # Salvar no banco
        try:
            conn = get_db_connection()
            cursor = conn.cursor()

            expires_at = datetime.now() + timedelta(hours=24)

            cursor.execute('''
                INSERT INTO neuro_tests (uuid, user_answers, depression_score, adhd_score,
                                       anxiety_score, neurological_score, total_score,
                                       customer_email, expires_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', (test_uuid, json.dumps(user_answers), depression_score, adhd_score,
                  anxiety_score, neurological_score, total_score, customer_email, expires_at))

            conn.commit()
            conn.close()
            
            print(f"✅ Teste neurológico salvo no banco: {test_uuid}")

        except sqlite3.Error as db_error:
            print(f"❌ Erro do banco de dados: {db_error}")
            return jsonify({"error": "Erro ao salvar no banco de dados"}), 500

        return jsonify({
            'success': True,
            'test_uuid': test_uuid,
            'depression_score': depression_score,
            'adhd_score': adhd_score,
            'anxiety_score': anxiety_score,
            'neurological_score': neurological_score,
            'total_score': total_score
        })

    except Exception as e:
        print(f"❌ Erro inesperado ao processar teste neurológico: {e}")
        import traceback
        traceback.print_exc()
        return jsonify({"error": f"Erro interno do servidor: {str(e)}"}), 500

@app.route('/create_neuro_payment', methods=['POST'])
def create_neuro_payment():
    """Cria um pagamento PIX para teste neurológico via Mercado Pago"""
    try:
        print("💳 Iniciando criação de pagamento neurológico...")
        
        data = request.get_json()
        if not data:
            return jsonify({"error": "Dados JSON inválidos"}), 400
            
        test_uuid = data.get('test_uuid')
        print(f"🆔 Test UUID: {test_uuid}")

        if not test_uuid:
            return jsonify({"error": "test_uuid é obrigatório"}), 400

        # Verificar se o teste existe
        try:
            conn = get_db_connection()
            cursor = conn.cursor()
            cursor.execute('SELECT * FROM neuro_tests WHERE uuid = ?', (test_uuid,))
            test_data = cursor.fetchone()

            if not test_data:
                conn.close()
                print(f"❌ Teste neurológico não encontrado: {test_uuid}")
                return jsonify({"error": "Teste não encontrado"}), 404
                
            print(f"✅ Teste neurológico encontrado no banco")

        except sqlite3.Error as db_error:
            print(f"❌ Erro ao buscar teste: {db_error}")
            return jsonify({"error": "Erro ao acessar banco de dados"}), 500

        # URL base para webhook
        base_url = os.getenv('BASE_URL', 'https://neuro-test.onrender.com')
        if 'localhost' in request.host_url or '127.0.0.1' in request.host_url:
            base_url = request.host_url.rstrip('/')

        print(f"🔗 Base URL: {base_url}")

        # Data de expiração
        expiration_date = datetime.now(timezone.utc) + timedelta(hours=2)
        expiration_formatted = expiration_date.strftime('%Y-%m-%dT%H:%M:%S.%f')[:-3] + 'Z'
        
        print(f"📅 Data de expiração formatada: {expiration_formatted}")

        # Criar pagamento no Mercado Pago
        payment_data = {
            "transaction_amount": 9.90,  # Valor para teste neurológico
            "description": "Teste de Saúde Neurológica - Resultado Completo",
            "payment_method_id": "pix",
            "payer": {
                "email": test_data[11] if test_data[11] else "cliente@neuro-test.com.br",
                "first_name": "Cliente",
                "last_name": "Neuro"
            },
            "external_reference": test_uuid,
            "notification_url": f"{base_url}/webhook/neuro_mercadopago",
            "date_of_expiration": expiration_formatted,
            "metadata": {
                "test_uuid": test_uuid,
                "integration": "neuro_test",
                "test_type": "neurological_health"
            }
        }

        print(f"💳 Dados do pagamento: {payment_data}")
        print(f"🔗 Webhook URL: {base_url}/webhook/neuro_mercadopago")

        try:
            payment_response = sdk.payment().create(payment_data)
            print(f"📤 Resposta do Mercado Pago: {payment_response}")

        except Exception as mp_error:
            print(f"❌ Erro na API do Mercado Pago: {mp_error}")
            conn.close()
            return jsonify({"error": f"Erro na API do Mercado Pago: {str(mp_error)}"}), 500

        if payment_response["status"] != 201:
            conn.close()
            print(f"❌ Erro MP - Status: {payment_response['status']}")
            return jsonify({
                "error": "Erro ao criar pagamento",
                "details": payment_response.get("response", {}),
                "status": payment_response.get("status")
            }), 500

        payment = payment_response["response"]
        payment_id = payment["id"]
        print(f"✅ Pagamento neurológico criado - ID: {payment_id}")

        # Obter dados do PIX
        pix_data = payment.get("point_of_interaction", {}).get("transaction_data", {})
        qr_code_text = pix_data.get("qr_code", "")
        qr_code_base64 = pix_data.get("qr_code_base64", "")

        print(f"🏦 PIX - Tem QR Code: {bool(qr_code_text)}, Tem Base64: {bool(qr_code_base64)}")

        # Se não tiver QR code base64, gerar um
        if not qr_code_base64 and qr_code_text:
            try:
                qr = qrcode.QRCode(version=1, box_size=10, border=5)
                qr.add_data(qr_code_text)
                qr.make(fit=True)

                img = qr.make_image(fill_color="black", back_color="white")
                img_buffer = io.BytesIO()
                img.save(img_buffer, format='PNG')
                qr_code_base64 = base64.b64encode(img_buffer.getvalue()).decode()
                print("✅ QR Code gerado localmente")
            except Exception as qr_error:
                print(f"❌ Erro ao gerar QR Code: {qr_error}")

        # Atualizar teste com dados do pagamento
        try:
            cursor.execute('''
                UPDATE neuro_tests
                SET payment_id = ?, qr_code_data = ?
                WHERE uuid = ?
            ''', (payment_id, qr_code_base64, test_uuid))

            conn.commit()
            conn.close()
            print("✅ Dados do pagamento neurológico salvos no banco")

        except sqlite3.Error as db_error:
            print(f"❌ Erro ao salvar dados do pagamento: {db_error}")
            conn.close()
            return jsonify({"error": "Erro ao salvar dados do pagamento"}), 500

        return jsonify({
            'success': True,
            'payment_id': payment_id,
            'qr_code_base64': qr_code_base64,
            'qr_code_text': qr_code_text,
            'expiration_time': 7200  # 2 horas em segundos
        })

    except Exception as e:
        print(f"❌ Erro inesperado ao criar pagamento neurológico: {e}")
        import traceback
        traceback.print_exc()
        return jsonify({"error": f"Erro interno: {str(e)}"}), 500

@app.route('/webhook/neuro_mercadopago', methods=['POST'])
def neuro_mercadopago_webhook():
    """Webhook para receber notificações do Mercado Pago - Teste Neurológico"""
    try:
        data = request.get_json()
        print(f"🔔 Webhook neurológico recebido: {data}")

        if not data:
            print("❌ Webhook sem dados")
            return jsonify({"status": "ok"}), 200

        # Log do webhook
        try:
            conn = get_db_connection()
            cursor = conn.cursor()

            payment_id = None
            if data.get('data', {}).get('id'):
                payment_id = data.get('data', {}).get('id')

            cursor.execute('''
                INSERT INTO neuro_webhook_logs (payment_id, status, data)
                VALUES (?, ?, ?)
            ''', (payment_id, data.get('action', ''), json.dumps(data)))

            # Verificar se é uma notificação de pagamento
            if (data.get('action') == 'payment.updated' or data.get('type') == 'payment'):
                payment_id = data.get('data', {}).get('id')

                if payment_id:
                    print(f"💳 Verificando pagamento neurológico ID: {payment_id}")

                    try:
                        # Buscar detalhes do pagamento
                        payment_info = sdk.payment().get(payment_id)

                        if payment_info["status"] == 200:
                            payment = payment_info["response"]
                            external_reference = payment.get("external_reference")
                            payment_status = payment.get("status")

                            print(f"💰 Payment ID: {payment_id}, Status: {payment_status}, Reference: {external_reference}")

                            if external_reference and payment_status in ['approved', 'authorized']:
                                # Atualizar status do teste
                                cursor.execute('''
                                    UPDATE neuro_tests
                                    SET payment_status = 'approved'
                                    WHERE uuid = ?
                                ''', (external_reference,))

                                if cursor.rowcount > 0:
                                    print(f"✅ PAGAMENTO NEUROLÓGICO APROVADO para teste: {external_reference}")
                                else:
                                    print(f"⚠️  Teste neurológico não encontrado para UUID: {external_reference}")

                            elif external_reference and payment_status in ['rejected', 'cancelled']:
                                cursor.execute('''
                                    UPDATE neuro_tests
                                    SET payment_status = 'rejected'
                                    WHERE uuid = ?
                                ''', (external_reference,))
                                print(f"❌ Pagamento neurológico rejeitado para teste: {external_reference}")

                    except Exception as mp_error:
                        print(f"❌ Erro ao buscar detalhes do pagamento neurológico: {mp_error}")

            conn.commit()
            conn.close()

        except sqlite3.Error as db_error:
            print(f"❌ Erro de banco no webhook neurológico: {db_error}")

        return jsonify({"status": "ok"}), 200

    except Exception as e:
        print(f"❌ Erro no webhook neurológico: {e}")
        import traceback
        traceback.print_exc()
        return jsonify({"error": str(e)}), 500

@app.route('/check_neuro_payment/<test_uuid>', methods=['GET'])
def check_neuro_payment(test_uuid):
    """Verifica o status do pagamento para um teste neurológico"""
    try:
        print(f"🔍 Verificando pagamento neurológico para UUID: {test_uuid}")
        
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute('SELECT * FROM neuro_tests WHERE uuid = ?', (test_uuid,))
        test_data = cursor.fetchone()
        conn.close()

        if not test_data:
            print(f"❌ Teste neurológico não encontrado: {test_uuid}")
            return jsonify({"error": "Teste não encontrado"}), 404

        # Mapear colunas
        columns = ['id', 'uuid', 'user_answers', 'depression_score', 'adhd_score',
                   'anxiety_score', 'neurological_score', 'total_score', 'payment_id',
                   'payment_status', 'qr_code_data', 'customer_email',
                   'created_at', 'expires_at']
        test_dict = dict(zip(columns, test_data))

        print(f"💰 Status do pagamento neurológico: {test_dict['payment_status']}")

        return jsonify({
            'test_uuid': test_dict['uuid'],
            'payment_status': test_dict['payment_status'],
            'depression_score': test_dict['depression_score'],
            'adhd_score': test_dict['adhd_score'],
            'anxiety_score': test_dict['anxiety_score'],
            'neurological_score': test_dict['neurological_score'],
            'total_score': test_dict['total_score'],
            'user_answers': json.loads(test_dict['user_answers']) if test_dict['user_answers'] else []
        })

    except Exception as e:
        print(f"❌ Erro ao verificar pagamento neurológico: {e}")
        return jsonify({"error": str(e)}), 500

@app.route('/get_neuro_result/<test_uuid>', methods=['GET'])
def get_neuro_result(test_uuid):
    """Retorna o resultado completo se o pagamento foi aprovado"""
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute('SELECT * FROM neuro_tests WHERE uuid = ?', (test_uuid,))
        test_data = cursor.fetchone()
        conn.close()

        if not test_data:
            return jsonify({"error": "Teste não encontrado"}), 404

        # Mapear colunas
        columns = ['id', 'uuid', 'user_answers', 'depression_score', 'adhd_score',
                   'anxiety_score', 'neurological_score', 'total_score', 'payment_id',
                   'payment_status', 'qr_code_data', 'customer_email',
                   'created_at', 'expires_at']
        test_dict = dict(zip(columns, test_data))

        if test_dict['payment_status'] != 'approved':
            return jsonify({
                "error": "Pagamento não aprovado",
                "payment_status": test_dict['payment_status']
            }), 403

        print(f"✅ Resultado neurológico liberado para teste: {test_uuid}")

        return jsonify({
            'success': True,
            'test_uuid': test_dict['uuid'],
            'depression_score': test_dict['depression_score'],
            'adhd_score': test_dict['adhd_score'],
            'anxiety_score': test_dict['anxiety_score'],
            'neurological_score': test_dict['neurological_score'],
            'total_score': test_dict['total_score'],
            'user_answers': json.loads(test_dict['user_answers']) if test_dict['user_answers'] else [],
            'payment_status': test_dict['payment_status']
        })

    except Exception as e:
        print(f"❌ Erro ao obter resultado neurológico: {e}")
        return jsonify({"error": str(e)}), 500

@app.route('/health', methods=['GET'])
def health():
    """Endpoint de saúde da aplicação neurológica"""
    try:
        # Testar conexão com banco
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute('SELECT COUNT(*) FROM neuro_tests')
        test_count = cursor.fetchone()[0]
        conn.close()
        db_status = "ok"
    except Exception as e:
        print(f"❌ Erro no health check do banco neurológico: {e}")
        db_status = f"error: {str(e)}"
        test_count = -1

    return jsonify({
        "status": "healthy",
        "timestamp": datetime.now().isoformat(),
        "version": "1.0.0-neurological",
        "environment": os.getenv('FLASK_ENV', 'development'),
        "database": {
            "status": db_status,
            "path": DB_PATH,
            "test_count": test_count
        },
        "mercadopago": {
            "token_configured": bool(MP_ACCESS_TOKEN),
            "token_type": "PRODUCTION" if not MP_ACCESS_TOKEN.startswith('TEST-') else "TEST"
        }
    })

@app.route('/neuro_stats', methods=['GET'])
def neuro_stats():
    """Estatísticas básicas do sistema neurológico"""
    try:
        conn = get_db_connection()
        cursor = conn.cursor()

        # Total de testes
        cursor.execute('SELECT COUNT(*) FROM neuro_tests')
        total_tests = cursor.fetchone()[0]

        # Testes pagos
        cursor.execute('SELECT COUNT(*) FROM neuro_tests WHERE payment_status = "approved"')
        paid_tests = cursor.fetchone()[0]

        # Médias por categoria
        cursor.execute('''
            SELECT AVG(depression_score), AVG(adhd_score), 
                   AVG(anxiety_score), AVG(neurological_score), AVG(total_score)
            FROM neuro_tests WHERE payment_status = "approved"
        ''')
        averages = cursor.fetchone()

        conn.close()

        return jsonify({
            "total_tests": total_tests,
            "paid_tests": paid_tests,
            "conversion_rate": round((paid_tests / max(total_tests, 1)) * 100, 2),
            "averages": {
                "depression": round(averages[0] or 0, 1),
                "adhd": round(averages[1] or 0, 1),
                "anxiety": round(averages[2] or 0, 1),
                "neurological": round(averages[3] or 0, 1),
                "total": round(averages[4] or 0, 1)
            }
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500

if __name__ == '__main__':
    port = int(os.getenv('PORT', 5000))
    debug = os.getenv('FLASK_DEBUG', 'False').lower() == 'true'

    print("🚀 Servidor Flask - Teste de Saúde Neurológica iniciado!")
    print(f"🔗 Porta: {port}")
    print(f"🔐 Debug: {debug}")
    print(f"🗄️  Database Path: {DB_PATH}")
    print("💳 Usando Mercado Pago")

    app.run(debug=debug, host='0.0.0.0', port=port)