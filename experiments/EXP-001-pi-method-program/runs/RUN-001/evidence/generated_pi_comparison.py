#!/usr/bin/env python3
"""
Programa para comparar diferentes métodos de cálculo de π
"""

import math
import time
from decimal import Decimal, getcontext
from typing import List, Tuple, Dict
import matplotlib.pyplot as plt

# Configurar precisão decimal
getcontext().prec = 100

def leibniz_pi(n_terms: int) -> Decimal:
    """Série de Leibniz: π/4 = 1 - 1/3 + 1/5 - 1/7 + ..."""
    result = Decimal(0)
    for i in range(n_terms):
        term = Decimal((-1)**i) / Decimal(2*i + 1)
        result += term
    return result * 4

def nilakantha_pi(n_terms: int) -> Decimal:
    """Série de Nilakantha: π = 3 + 4/(2*3*4) - 4/(4*5*6) + 4/(6*7*8) - ..."""
    result = Decimal(3)
    sign = 1
    for i in range(1, n_terms + 1):
        a = 2 * i
        term = Decimal(4) * Decimal(sign) / Decimal(a * (a+1) * (a+2))
        result += term
        sign *= -1
    return result

def machin_pi(n_terms: int) -> Decimal:
    """Fórmula de Machin: π/4 = 4*arctan(1/5) - arctan(1/239)"""
    def arctan(x: Decimal, terms: int) -> Decimal:
        result = Decimal(0)
        for i in range(terms):
            term = Decimal((-1)**i) * (x**(2*i + 1)) / Decimal(2*i + 1)
            result += term
        return result
    
    pi_4 = 4 * arctan(Decimal(1)/Decimal(5), n_terms) - arctan(Decimal(1)/Decimal(239), n_terms)
    return pi_4 * 4

def gauss_legendre_pi(iterations: int) -> Decimal:
    """Algoritmo de Gauss-Legendre"""
    a = Decimal(1)
    b = Decimal(1) / Decimal(2).sqrt()
    t = Decimal(1) / Decimal(4)
    p = Decimal(1)
    
    for _ in range(iterations):
        a_new = (a + b) / 2
        b_new = (a * b).sqrt()
        t_new = t - p * (a - a_new) ** 2
        a, b, t, p = a_new, b_new, t_new, 2 * p
    
    return (a + b) ** 2 / (4 * t)

def ramanujan_pi(n_terms: int) -> Decimal:
    """Fórmula de Ramanujan para π"""
    result = Decimal(0)
    for k in range(n_terms):
        numerator = Decimal(math.factorial(4*k)) * (1103 + 26390*k)
        denominator = (Decimal(math.factorial(k)) ** 4) * (396 ** (4*k))
        result += numerator / denominator
    
    result = result * (2 * Decimal(2).sqrt()) / Decimal(9801)
    return 1 / result

def calculate_digits_accuracy(calculated: Decimal, reference: str = str(math.pi)) -> int:
    """Calcula quantos dígitos corretos o método obteve"""
    calc_str = str(calculated)
    correct_digits = 0
    
    for i, (c1, c2) in enumerate(zip(calc_str, reference)):
        if c1 == c2:
            correct_digits += 1
        else:
            break
    
    return correct_digits - 2  # Subtrai 2 para desconsiderar "3."

def test_method(method_func, method_name: str, target_digits: int = 10) -> Dict:
    """Testa um método de cálculo de π"""
    print(f"\nTestando {method_name}...")
    
    # Determina parâmetros apropriados
    if method_name in ["Leibniz", "Nilakantha", "Machin", "Ramanujan"]:
        n_terms = 1000 if method_name == "Ramanujan" else 100000
    else:
        n_terms = 5
    
    start_time = time.time()
    try:
        result = method_func(n_terms)
        elapsed_time = time.time() - start_time
        
        # Calcular precisão
        pi_reference = Decimal(str(math.pi))
        correct_digits = calculate_digits_accuracy(result)
        
        return {
            'name': method_name,
            'result': str(result)[:target_digits+2],  # +2 para "3."
            'correct_digits': correct_digits,
            'time': elapsed_time,
            'params': n_terms
        }
    except Exception as e:
        return {
            'name': method_name,
            'error': str(e),
            'time': time.time() - start_time
        }

def run_comprehensive_tests():
    """Executa testes abrangentes dos métodos"""
    print("="*60)
    print("COMPARAÇÃO DE MÉTODOS PARA CÁLCULO DE π")
    print("="*60)
    
    methods = [
        (leibniz_pi, "Leibniz"),
        (nilakantha_pi, "Nilakantha"),
        (machin_pi, "Machin"),
        (gauss_legendre_pi, "Gauss-Legendre"),
        (ramanujan_pi, "Ramanujan")
    ]
    
    results = []
    
    for method_func, method_name in methods:
        result = test_method(method_func, method_name)
        results.append(result)
        
        if 'error' in result:
            print(f"  ❌ Erro: {result['error']}")
        else:
            print(f"  ✅ Resultado: {result['result']}")
            print(f"     Dígitos corretos: {result['correct_digits']}")
            print(f"     Tempo: {result['time']:.4f}s")
    
    return results

def create_visualization(results: List[Dict]):
    """Cria gráficos de comparação"""
    fig, axes = plt.subplots(1, 2, figsize=(14, 5))
    
    names = [r['name'] for r in results if 'error' not in r]
    times = [r['time'] for r in results if 'error' not in r]
    digits = [r['correct_digits'] for r in results if 'error' not in r]
    
    # Gráfico de tempo
    axes[0].bar(names, times, color=['#FF6B6B', '#4ECDC4', '#45B7D1', '#96CEB4', '#FFEEAD'])
    axes[0].set_title('Tempo de Execução (s)', fontsize=12)
    axes[0].set_ylabel('Tempo (segundos)')
    axes[0].tick_params(axis='x', rotation=45)
    
    # Adicionar valores nas barras
    for i, v in enumerate(times):
        axes[0].text(i, v + 0.01, f'{v:.4f}s', ha='center', fontsize=9)
    
    # Gráfico de precisão
    bars = axes[1].bar(names, digits, color=['#FF6B6B', '#4ECDC4', '#45B7D1', '#96CEB4', '#FFEEAD'])
    axes[1].set_title('Dígitos Corretos de π', fontsize=12)
    axes[1].set_ylabel('Número de dígitos')
    axes[1].tick_params(axis='x', rotation=45)
    
    # Adicionar valores nas barras
    for i, v in enumerate(digits):
        axes[1].text(i, v + 0.5, str(v), ha='center', fontsize=11, fontweight='bold')
    
    plt.tight_layout()
    plt.savefig('/work/outputs/pi_comparison.png', dpi=150, bbox_inches='tight')
    print("\n📊 Gráfico salvo em: /work/outputs/pi_comparison.png")
    plt.close()

def main():
    """Função principal"""
    print("🚀 Iniciando testes de cálculo de π...")
    
    # Executar testes
    results = run_comprehensive_tests()
    
    # Criar visualização
    try:
        create_visualization(results)
    except ImportError:
        print("⚠️  Matplotlib não disponível. Pulando visualização.")
    
    # Resumo final
    print("\n" + "="*60)
    print("RESUMO FINAL")
    print("="*60)
    
    # Ordenar por precisão
    valid_results = [r for r in results if 'error' not in r]
    sorted_by_precision = sorted(valid_results, key=lambda x: x['correct_digits'], reverse=True)
    
    print("\n🏆 Melhor método por precisão:")
    for i, result in enumerate(sorted_by_precision[:3], 1):
        print(f"{i}. {result['name']}: {result['correct_digits']} dígitos corretos")
    
    # Ordenar por tempo
    sorted_by_time = sorted(valid_results, key=lambda x: x['time'])
    print("\n⚡ Melhor método por velocidade:")
    for i, result in enumerate(sorted_by_time[:3], 1):
        print(f"{i}. {result['name']}: {result['time']:.4f}s")
    
    print("\n✅ Testes concluídos com sucesso!")

if __name__ == "__main__":
    main()
